from dataclasses import dataclass, field
from typing import Annotated, Literal, final

from pydantic import Field

from harnessed.output.result import RunResult

from .base import RecordedEvent, TransientEvent
from .compaction import CompactionAppliedEvent
from .kinds import EventKind
from .live import LiveEvent
from .model import ModelRequestedEvent, ModelRequestFailedEvent
from .observations import SpillCreatedEvent, SpillExpiredEvent
from .subagents import (
    SubagentApprovalRequestedEvent,
    SubagentFinishedEvent,
    SubagentLinkedEvent,
    SubagentMessageSentEvent,
    SubagentStartedEvent,
    SubagentUpdatedEvent,
)
from .tools import (
    ToolCallFinishedEvent,
    ToolCallRequestedEvent,
    ToolExecutionStartedEvent,
    ToolProgressEvent,
)


@final
@dataclass(frozen=True, slots=True)
class RunResultEvent[T](TransientEvent[T]):
    __hash__ = None
    type: Literal[EventKind.RUN_RESULT] = field(default=EventKind.RUN_RESULT, kw_only=True)
    result: RunResult[T]


type StreamEvent[T] = Annotated[
    (
        LiveEvent
        | RunResultEvent[T]
        | ToolCallRequestedEvent
        | ToolExecutionStartedEvent
        | ToolProgressEvent
        | ToolCallFinishedEvent
        | CompactionAppliedEvent
        | ModelRequestedEvent
        | ModelRequestFailedEvent
        | SpillCreatedEvent
        | SpillExpiredEvent
        | SubagentLinkedEvent
        | SubagentStartedEvent
        | SubagentFinishedEvent
        | SubagentApprovalRequestedEvent
        | SubagentUpdatedEvent
        | SubagentMessageSentEvent
    ),
    Field(discriminator="type"),
]


type StreamItem[T] = StreamEvent[T] | RecordedEvent | TransientEvent[T]
