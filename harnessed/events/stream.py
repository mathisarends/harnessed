from typing import Annotated

from pydantic import Field

from .base import RecordedEvent, TransientEvent
from .compaction import Compaction
from .completion import TurnResultEvent as TurnResultEvent
from .live import LiveEvent
from .model import Model
from .observations import Spill
from .subagents import Subagent
from .tools import Tool

type StreamEvent[T] = Annotated[
    (
        LiveEvent[T]
        | Tool.CallRequestedEvent
        | Tool.ExecutionStartedEvent
        | Tool.ProgressEvent
        | Tool.CallFinishedEvent
        | Compaction.AppliedEvent
        | Model.RequestedEvent
        | Model.RequestFailedEvent
        | Spill.CreatedEvent
        | Spill.ExpiredEvent
        | Subagent.LinkedEvent
        | Subagent.StartedEvent
        | Subagent.FinishedEvent
        | Subagent.ApprovalRequestedEvent
        | Subagent.UpdatedEvent
        | Subagent.MessageSentEvent
    ),
    Field(discriminator="type"),
]


type StreamItem[T] = StreamEvent[T] | RecordedEvent | TransientEvent[T]
