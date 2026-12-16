from dataclasses import field
from typing import Literal, TypeAlias

from pydantic.dataclasses import dataclass

from harnessed.models import Decision, ToolCall, ToolCallDelta, ToolCallStart, ToolResult
from harnessed.models.values import VALUE_CONFIG, NonEmptyText

from .approvals import PolicySource
from .base import Identifier, RecordedEvent, TransientEvent
from .kinds import EventKind


@dataclass(frozen=True, config=VALUE_CONFIG)
class ToolPolicyAppliedEvent(RecordedEvent):
    """Record the final policy decision for one call.

    ``reason`` holds what a ``Denial`` told the model; a denial without one
    leaves it None.
    """

    __hash__ = None

    type: Literal[EventKind.TOOL_POLICY_APPLIED] = field(
        default=EventKind.TOOL_POLICY_APPLIED, kw_only=True
    )
    call_id: Identifier
    decision: Decision
    source: PolicySource = PolicySource.POLICY
    reason: NonEmptyText | None = field(default=None, kw_only=True)

    def __post_init__(self) -> None:
        if self.decision not in (Decision.ALLOW, Decision.DENY):
            raise ValueError("ToolPolicyAppliedEvent requires a final decision")
        if self.reason is not None and self.decision is not Decision.DENY:
            raise ValueError("Only a denial carries a reason")


@dataclass(frozen=True, config=VALUE_CONFIG)
class ToolExecutionStartedEvent(RecordedEvent):
    __hash__ = None

    type: Literal[EventKind.TOOL_EXECUTION_STARTED] = field(
        default=EventKind.TOOL_EXECUTION_STARTED, kw_only=True
    )
    call_id: Identifier
    retryable: bool = False
    """Whether the tool, as bound when it started, may run again if its outcome is lost."""


@dataclass(frozen=True, config=VALUE_CONFIG)
class ToolExecutionFinishedEvent(RecordedEvent):
    """The unreviewed execution receipt, saved before ordered result review.

    Text respects the captured output limit. This is audit data, not a
    model-visible result. Recovery must never bypass ReviewToolResult by
    publishing this receipt as ToolCallFinishedEvent.
    """

    __hash__ = None
    type: Literal[EventKind.TOOL_EXECUTION_FINISHED] = field(
        default=EventKind.TOOL_EXECUTION_FINISHED, kw_only=True
    )
    call_id: Identifier
    result: ToolResult


@dataclass(frozen=True, config=VALUE_CONFIG)
class ToolCallRequestedEvent(RecordedEvent):
    """A complete call accepted for scheduling, before policy or execution."""

    __hash__ = None

    type: Literal[EventKind.TOOL_CALL_REQUESTED] = field(
        default=EventKind.TOOL_CALL_REQUESTED, kw_only=True
    )
    call: ToolCall

    @property
    def name(self) -> str:
        return self.call.name


@dataclass(frozen=True, config=VALUE_CONFIG)
class ToolCallFinishedEvent(RecordedEvent):
    """The final reviewed and limited result, committed in model call order.

    Shared by the session log and UI stream, including calls denied before
    execution and synthetic recovery errors. Raw execution receipts are separate.
    """

    __hash__ = None

    type: Literal[EventKind.TOOL_CALL_FINISHED] = field(
        default=EventKind.TOOL_CALL_FINISHED, kw_only=True
    )
    call: ToolCall
    result: ToolResult

    @property
    def call_id(self) -> str:
        return self.call.id


@dataclass(frozen=True, config=VALUE_CONFIG)
class ToolProgressEvent(RecordedEvent):
    __hash__ = None

    type: Literal[EventKind.TOOL_PROGRESS] = field(default=EventKind.TOOL_PROGRESS, kw_only=True)
    call_id: Identifier
    text: str


@dataclass(frozen=True, slots=True, config=VALUE_CONFIG)
class ToolCallGenerationStartedEvent(TransientEvent):
    """The model began generating a call preview; no tool has been scheduled."""

    type: Literal[EventKind.TOOL_CALL_GENERATION_STARTED] = field(
        default=EventKind.TOOL_CALL_GENERATION_STARTED, kw_only=True
    )
    message_id: str
    call: ToolCallStart


@dataclass(frozen=True, slots=True, config=VALUE_CONFIG)
class ToolArgumentsDeltaEvent(TransientEvent):
    type: Literal[EventKind.TOOL_ARGUMENTS_DELTA] = field(
        default=EventKind.TOOL_ARGUMENTS_DELTA, kw_only=True
    )
    message_id: str
    delta: ToolCallDelta


class Tool:
    PolicyAppliedEvent: TypeAlias = ToolPolicyAppliedEvent
    ExecutionStartedEvent: TypeAlias = ToolExecutionStartedEvent
    ExecutionFinishedEvent: TypeAlias = ToolExecutionFinishedEvent
    CallRequestedEvent: TypeAlias = ToolCallRequestedEvent
    CallFinishedEvent: TypeAlias = ToolCallFinishedEvent
    ProgressEvent: TypeAlias = ToolProgressEvent
    CallGenerationStartedEvent: TypeAlias = ToolCallGenerationStartedEvent
    ArgumentsDeltaEvent: TypeAlias = ToolArgumentsDeltaEvent
