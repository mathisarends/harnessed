from dataclasses import replace

from harnessed.models import ToolArgumentsMode

from .messages import Reasoning, Text
from .tools import Tool


def coalesce_deltas[E](previous: E, event: E) -> E | None:
    """Fold adjacent deltas of the same message into one, or return None.

    Text and reasoning fragments concatenate. Argument APPEND fragments of the
    same call concatenate and keep the newer name and call ID; a REPLACE snapshot
    supersedes any earlier fragment of its call. Everything else stays separate.
    """
    if (
        isinstance(previous, Text.DeltaEvent)
        and isinstance(event, Text.DeltaEvent)
        and previous.text_part == event.text_part
    ) or (isinstance(previous, Reasoning.DeltaEvent) and isinstance(event, Reasoning.DeltaEvent)):
        if previous.message_id == event.message_id:
            return replace(event, text=previous.text + event.text)
    elif isinstance(previous, Tool.ArgumentsDeltaEvent) and isinstance(
        event, Tool.ArgumentsDeltaEvent
    ):
        before, after = previous.delta, event.delta
        if previous.message_id != event.message_id or before.index != after.index:
            return None
        if after.mode is ToolArgumentsMode.REPLACE:
            return event
        if before.mode is ToolArgumentsMode.APPEND:
            merged = replace(after, arguments=before.arguments + after.arguments)
            return replace(event, delta=merged)
    return None
