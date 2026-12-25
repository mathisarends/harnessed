from dataclasses import replace

from harnessed.models import ToolArgumentsMode

from .messages import ReasoningDeltaEvent, TextDeltaEvent
from .tools import ToolArgumentsDeltaEvent


def coalesce_deltas[E](previous: E, event: E) -> E | None:
    match previous:
        case TextDeltaEvent() if isinstance(event, TextDeltaEvent):
            same_part = previous.text_part == event.text_part
            if same_part and previous.message_id == event.message_id:
                return replace(event, text=previous.text + event.text)
        case ReasoningDeltaEvent() if isinstance(event, ReasoningDeltaEvent):
            if previous.message_id == event.message_id:
                return replace(event, text=previous.text + event.text)
        case ToolArgumentsDeltaEvent() if isinstance(event, ToolArgumentsDeltaEvent):
            before, after = previous.delta, event.delta
            if previous.message_id != event.message_id or before.index != after.index:
                return None
            if after.mode is ToolArgumentsMode.REPLACE:
                return event
            if before.mode is ToolArgumentsMode.APPEND:
                merged = replace(after, arguments=before.arguments + after.arguments)
                return replace(event, delta=merged)
    return None
