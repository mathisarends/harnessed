from dataclasses import field
from typing import Literal

from pydantic.dataclasses import dataclass

from harnessed.errors import RecordError
from harnessed.models import (
    VALUE_CONFIG,
    Decision,
    NonEmptyText,
    ToolCall,
    ToolCallDelta,
    ToolCallStart,
    ToolResult,
)

from .approvals import PolicySource
from .base import Identifier, RecordedEvent, TransientEvent
from .kinds import EventKind


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class ToolPolicyAppliedEvent(RecordedEvent):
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
            raise RecordError("ToolPolicyAppliedEvent requires a final decision")
        self._check_reason()

    def _check_reason(self) -> None:
        if self.reason is not None and self.decision is not Decision.DENY:
            raise RecordError("Only a denial carries a reason")


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class ToolExecutionStartedEvent(RecordedEvent):
    __hash__ = None

    type: Literal[EventKind.TOOL_EXECUTION_STARTED] = field(
        default=EventKind.TOOL_EXECUTION_STARTED, kw_only=True
    )
    call_id: Identifier
    retryable: bool = False


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class ToolExecutionFinishedEvent(RecordedEvent):
    __hash__ = None
    type: Literal[EventKind.TOOL_EXECUTION_FINISHED] = field(
        default=EventKind.TOOL_EXECUTION_FINISHED, kw_only=True
    )
    call_id: Identifier
    result: ToolResult


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class ToolCallRequestedEvent(RecordedEvent):
    __hash__ = None

    type: Literal[EventKind.TOOL_CALL_REQUESTED] = field(
        default=EventKind.TOOL_CALL_REQUESTED, kw_only=True
    )
    call: ToolCall
    parent_call_id: Identifier | None = field(default=None, kw_only=True)

    @property
    def name(self) -> str:
        return self.call.name


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class ToolCallFinishedEvent(RecordedEvent):
    __hash__ = None

    type: Literal[EventKind.TOOL_CALL_FINISHED] = field(
        default=EventKind.TOOL_CALL_FINISHED, kw_only=True
    )
    call: ToolCall
    result: ToolResult
    parent_call_id: Identifier | None = field(default=None, kw_only=True)

    @property
    def call_id(self) -> str:
        return self.call.id


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class ToolProgressEvent(RecordedEvent):
    __hash__ = None

    type: Literal[EventKind.TOOL_PROGRESS] = field(default=EventKind.TOOL_PROGRESS, kw_only=True)
    call_id: Identifier
    text: str


@dataclass(frozen=True, slots=True, config=VALUE_CONFIG)
class ToolCallGenerationStartedEvent(TransientEvent):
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
