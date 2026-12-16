"""Records of the session state that a checkpoint keeps and queries return.

Events are the live vocabulary of streams and hooks and may change with it.
These records hold only what a session needs to continue, so changing an
event does not change what stores hold. A live and a reopened session answer
``session.parent``, ``turn.start`` and the approval queries with the same
records.
"""

from dataclasses import field, replace
from typing import Annotated, Self

from pydantic import Field, NonNegativeInt
from pydantic.dataclasses import dataclass

from harnessed.events import (
    ApprovalRequestedEvent,
    ApprovalResolvedEvent,
    InboxAddedEvent,
    InboxMode,
    OutputValidatedEvent,
    OutputValidationFailedEvent,
    SubagentLinkedEvent,
    TurnStartedEvent,
)
from harnessed.events.base import Identifier, StepNumber
from harnessed.events.turn import FinalStepPolicy, TurnLimits
from harnessed.models import (
    ApprovalSource,
    Decision,
    ExecutionContext,
    GenerationSettings,
    OutputSchema,
    ReviewOutcome,
    ToolCall,
    UserMessage,
)
from harnessed.models.values import JSONValue

from .documents import STORAGE_CONFIG


@dataclass(frozen=True, config=STORAGE_CONFIG)
class QueuedInput:
    """Input that waits for the next turn or step.

    A structured request stores only the key of its output type. Reopening
    looks the key up among the types the application registers, so the schema
    sent to the model and the validation are those of the type as it is now.
    """

    __hash__ = None

    message: UserMessage
    mode: InboxMode
    settings: GenerationSettings = field(default_factory=GenerationSettings)
    created_at: Annotated[float, Field(ge=0)] = 0.0
    output_type: Identifier | None = None
    user_instruction: str | None = None
    limits: TurnLimits = field(default_factory=TurnLimits)

    def __post_init__(self) -> None:
        # Building the event applies its routing rules, so a stored item that
        # breaks them is unreadable instead of failing when the session opens.
        if self.output_type is not None and self.mode is not InboxMode.FOLLOWUP:
            raise ValueError("Only a new turn can declare an output type")
        _ = self.event(None)

    @classmethod
    def of(cls, event: InboxAddedEvent) -> Self:
        return cls(
            event.message,
            event.mode,
            event.settings,
            event.created_at,
            _output_key(event.output_schema),
            event.user_instruction,
            event.limits,
        )

    def event(self, output_schema: OutputSchema | None) -> InboxAddedEvent:
        """The queued event, with the schema registered now for ``output_type``."""
        queued = InboxAddedEvent.create(
            self.message,
            self.mode,
            settings=self.settings,
            output_schema=output_schema,
            limits=self.limits,
            user_instruction=self.user_instruction,
        )
        return replace(queued, created_at=self.created_at)


@dataclass(frozen=True, config=STORAGE_CONFIG)
class TurnStart:
    """How a turn was started: its input, settings, output type and ceilings.

    ``output_type`` is the key of the structured output type, or ``None``
    for a text turn. ``prior_tokens`` counts the tokens that the run had
    spent before this turn, when it continues the budget of earlier work.
    """

    __hash__ = None

    turn_id: Identifier
    input_id: str | None = None
    settings: GenerationSettings = field(default_factory=GenerationSettings)
    output_type: Identifier | None = None
    limits: TurnLimits = field(default_factory=TurnLimits)
    final_step: FinalStepPolicy = FinalStepPolicy.NONE
    prior_tokens: NonNegativeInt = 0

    @classmethod
    def of(cls, event: TurnStartedEvent) -> Self:
        return cls(
            event.turn_id,
            event.input_id,
            event.settings,
            _output_key(event.output_schema),
            event.limits,
            event.final_step,
            event.prior_tokens,
        )

    def event(self, output_schema: OutputSchema | None) -> TurnStartedEvent:
        """The start event, with the schema registered now for ``output_type``."""
        return TurnStartedEvent(
            self.turn_id,
            self.input_id,
            self.settings,
            output_schema=output_schema,
            limits=self.limits,
            final_step=self.final_step,
            prior_tokens=self.prior_tokens,
        )


def _output_key(schema: OutputSchema | None) -> str | None:
    """The key a stored record keeps instead of the schema itself."""
    return schema.id if schema is not None else None


@dataclass(frozen=True, config=STORAGE_CONFIG)
class AcceptedOutput:
    """A structured answer of the latest step that passed validation."""

    __hash__ = None

    id: Identifier
    schema_id: Identifier
    message_id: Identifier
    data: JSONValue
    call_id: str | None = None

    @classmethod
    def of(cls, event: OutputValidatedEvent) -> Self:
        return cls(event.id, event.schema_id, event.message_id, event.data, event.call_id)


@dataclass(frozen=True, config=STORAGE_CONFIG)
class RejectedOutput:
    """A structured answer of the latest step that failed validation."""

    schema_id: Identifier
    message_id: Identifier
    attempt: StepNumber
    message: str
    call_id: str | None = None

    @classmethod
    def of(cls, event: OutputValidationFailedEvent) -> Self:
        return cls(event.schema_id, event.message_id, event.attempt, event.message, event.call_id)


@dataclass(frozen=True, config=STORAGE_CONFIG)
class ParentLink:
    """Where a child session came from: its parent's session, turn and delegation call.

    ``agent`` names the specialist that runs the child. ``depth`` counts the
    delegations above it, from one, and ``depth_limit`` is the deepest a
    delegation below it may reach.
    """

    session_id: Identifier
    turn_id: Identifier
    call_id: Identifier
    agent: Identifier
    depth: StepNumber
    depth_limit: StepNumber

    @classmethod
    def of(cls, event: SubagentLinkedEvent) -> Self:
        return cls(
            event.parent_session_id,
            event.parent_turn_id,
            event.parent_call_id,
            event.agent,
            event.depth,
            event.depth_limit,
        )

    def event(self) -> SubagentLinkedEvent:
        return SubagentLinkedEvent(
            self.session_id, self.turn_id, self.call_id, self.agent, self.depth, self.depth_limit
        )


@dataclass(frozen=True, config=STORAGE_CONFIG)
class PendingApproval:
    """An approval request that waits for its answer.

    It keeps the call and everything shown to the person who decides. A
    reopened session closes it as interrupted, and the call asks again.
    """

    __hash__ = None

    request_id: Identifier
    call: ToolCall
    reason: str
    scope: Identifier
    grant_id: str | None = None
    identity: str | None = None
    execution: ExecutionContext | None = None
    human: bool = False
    review: ReviewOutcome | None = None

    @classmethod
    def of(cls, request: ApprovalRequestedEvent) -> Self:
        return cls(
            request.request_id,
            request.call,
            request.reason,
            request.scope,
            request.grant_id,
            request.identity,
            request.execution,
            request.human,
            request.review,
        )

    def request(self) -> ApprovalRequestedEvent:
        return ApprovalRequestedEvent(
            self.request_id,
            self.call,
            self.reason,
            self.scope,
            self.grant_id,
            self.identity,
            execution=self.execution,
            human=self.human,
            review=self.review,
        )


@dataclass(frozen=True, config=STORAGE_CONFIG)
class ApprovalGrant:
    """A remembered permission: the tool or identity it allows within its scope.

    A grant holds no arguments of the call it answered. It matches later calls
    by scope and by ``identity``, or by ``tool`` when it has no identity, and is
    revoked by ``request_id``. Revoked and one-off decisions are never stored.
    ``call_id`` and ``reason`` describe the call that was answered.
    """

    request_id: Identifier
    tool: str
    scope: Identifier
    identity: str | None = None
    call_id: str = ""
    reason: str = ""
    source: ApprovalSource | None = None
    review: ReviewOutcome | None = None

    @classmethod
    def of(
        cls,
        request: ApprovalRequestedEvent,
        resolution: ApprovalResolvedEvent | None,
    ) -> Self:
        if (
            resolution is None
            or resolution.request_id != request.request_id
            or not resolution.remember
            or request.grant_id is not None
        ):
            raise ValueError("Only a remembered approval is a grant")
        return cls(
            request.request_id,
            request.call.name,
            request.scope,
            request.identity,
            request.call.id,
            request.reason,
            resolution.source,
            resolution.review,
        )

    def request(self) -> ApprovalRequestedEvent:
        call = ToolCall(self.tool, id=self.call_id) if self.call_id else ToolCall(self.tool)
        return ApprovalRequestedEvent(
            self.request_id,
            call,
            self.reason,
            self.scope,
            identity=self.identity,
            review=self.review,
        )

    def resolution(self) -> ApprovalResolvedEvent:
        return ApprovalResolvedEvent(
            self.request_id,
            Decision.ALLOW,
            remember=True,
            source=self.source,
            review=self.review,
        )
