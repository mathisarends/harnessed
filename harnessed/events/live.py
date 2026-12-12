from dataclasses import fields
from typing import get_args, get_origin

from .approvals import Approval
from .compaction import Compaction
from .completion import TurnResultEvent
from .messages import Reasoning, Text
from .model import Model
from .session import Session
from .tools import Tool

type LiveEvent[T] = (
    Text.DeltaEvent
    | Reasoning.DeltaEvent
    | Tool.CallGenerationStartedEvent
    | Tool.ArgumentsDeltaEvent
    | Approval.NeededEvent
    | Session.StatusChangedEvent
    | TurnResultEvent[T]
    | Compaction.StartedEvent
    | Compaction.FinishedEvent
    | Model.AttemptStartedEvent
    | Model.AttemptFinishedEvent
    | Model.RetryScheduledEvent
)


def _live_event_types() -> dict[str, type]:
    events: dict[str, type] = {}
    for item in get_args(LiveEvent.__value__):
        kind = get_origin(item) or item
        tag = next(field.default for field in fields(kind) if field.name == "type")
        events[str(tag)] = kind
    return events


LIVE_EVENT_TYPES = _live_event_types()
