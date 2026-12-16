"""Stored forms of the few events a checkpoint or session state keeps.

Events are the live vocabulary of streams and hooks and may change with it.
These records hold only what a session needs to continue, so changing an
event does not change what stores hold.
"""

from dataclasses import field, replace
from typing import Annotated, Self

from pydantic import Field, NonNegativeInt
from pydantic.dataclasses import dataclass

from harnessed.events import Inbox, InboxMode, Output, Subagent, Turn
from harnessed.events.base import Identifier, StepNumber
from harnessed.events.turn import FinalStepPolicy, TurnLimits
from harnessed.models import GenerationSettings, OutputSchema, UserMessage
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
    def of(cls, event: Inbox.AddedEvent) -> Self:
        return cls(
            event.message,
            event.mode,
            event.settings,
            event.created_at,
            _output_key(event.output_schema),
            event.user_instruction,
            event.limits,
        )

    def event(self, output_schema: OutputSchema | None) -> Inbox.AddedEvent:
        """The queued event, with the schema registered now for ``output_type``."""
        queued = Inbox.AddedEvent.create(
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
    """How the open turn was started: its input, settings, output type and ceilings."""

    __hash__ = None

    turn_id: Identifier
    input_id: str | None = None
    settings: GenerationSettings = field(default_factory=GenerationSettings)
    output_type: Identifier | None = None
    limits: TurnLimits = field(default_factory=TurnLimits)
    final_step: FinalStepPolicy = FinalStepPolicy.NONE
    prior_tokens: NonNegativeInt = 0

    @classmethod
    def of(cls, event: Turn.StartedEvent) -> Self:
        return cls(
            event.turn_id,
            event.input_id,
            event.settings,
            _output_key(event.output_schema),
            event.limits,
            event.final_step,
            event.prior_tokens,
        )

    def event(self, output_schema: OutputSchema | None) -> Turn.StartedEvent:
        """The start event, with the schema registered now for ``output_type``."""
        return Turn.StartedEvent(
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
    def of(cls, event: Output.ValidatedEvent) -> Self:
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
    def of(cls, event: Output.ValidationFailedEvent) -> Self:
        return cls(event.schema_id, event.message_id, event.attempt, event.message, event.call_id)


@dataclass(frozen=True, config=STORAGE_CONFIG)
class ParentLink:
    """Where a child session came from: its parent's session, turn and delegation call."""

    session_id: Identifier
    turn_id: Identifier
    call_id: Identifier
    agent: Identifier
    depth: StepNumber
    depth_limit: StepNumber

    @classmethod
    def of(cls, event: Subagent.LinkedEvent) -> Self:
        return cls(
            event.parent_session_id,
            event.parent_turn_id,
            event.parent_call_id,
            event.agent,
            event.depth,
            event.depth_limit,
        )

    def event(self) -> Subagent.LinkedEvent:
        return Subagent.LinkedEvent(
            self.session_id, self.turn_id, self.call_id, self.agent, self.depth, self.depth_limit
        )
