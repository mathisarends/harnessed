import json
from collections.abc import Iterable
from dataclasses import replace
from itertools import chain
from typing import Self

from harnessed.events import (
    RecordedEvent,
    ToolCallFinishedEvent,
    ToolCallRequestedEvent,
    ToolExecutionFinishedEvent,
    ToolExecutionStartedEvent,
)
from harnessed.models import ToolCall, ToolStatus, to_dict

from .checkpoint import CallCheckpoint, NestedCallCheckpoint

_MAX_ARGUMENT_CHARS = 80
_MAX_CALL_CHARS = 240
_MAX_REPORTED_CALLS = 50


class NestedCallLedger:
    def __init__(self, calls: Iterable[NestedCallCheckpoint] = ()) -> None:
        self._calls = {call.id: call for call in calls}

    @classmethod
    def restore(cls, calls: Iterable[CallCheckpoint]) -> Self:
        return cls(chain.from_iterable(call.nested for call in calls))

    def observe(self, event: RecordedEvent) -> bool:
        match event:
            case ToolCallRequestedEvent(call=call, parent_call_id=str(parent)):
                self._calls[call.id] = NestedCallCheckpoint(call.id, parent, _summary(call))
            case ToolCallFinishedEvent(call_id=call_id) if call_id in self._calls:
                self._calls[call_id] = replace(
                    self._calls[call_id], status=event.result.status, finished=True
                )
            case ToolExecutionStartedEvent(call_id=call_id) if call_id in self._calls:
                self._calls[call_id] = replace(
                    self._calls[call_id], started=True, retryable=event.retryable, status=None
                )
            case ToolExecutionFinishedEvent(call_id=call_id) if call_id in self._calls:
                self._calls[call_id] = replace(self._calls[call_id], status=event.result.status)
            case _:
                return False
        return True

    def forget(self, call_id: str) -> None:
        for call in self.below(call_id):
            del self._calls[call.id]

    def below(self, call_id: str) -> tuple[NestedCallCheckpoint, ...]:
        family = {call_id}
        found: list[NestedCallCheckpoint] = []
        for call in self._calls.values():
            if call.parent_id in family:
                family.add(call.id)
                found.append(call)
        return tuple(found)

    def root(self, call_id: str) -> str:
        while call_id in self._calls:
            call_id = self._calls[call_id].parent_id
        return call_id

    def unfinished(self, call_id: str) -> bool:
        call = self._calls.get(call_id)
        return call is not None and not call.finished

    def running(self, call_id: str) -> bool:
        call = self._calls.get(call_id)
        return call is not None and call.started and call.status is None

    def repeatable(self, call_id: str) -> bool:
        return all(call.retryable for call in self.below(call_id) if call.started)

    def report(self, call_id: str) -> str | None:
        effects = [call for call in self.below(call_id) if call.started and not call.retryable]
        if not effects:
            return None
        lines = ["It had already made these tool calls:"]
        lines.extend(
            f"- {call.summary}: {call.status if call.status is not None else ToolStatus.UNKNOWN}"
            for call in effects[:_MAX_REPORTED_CALLS]
        )
        omitted = len(effects) - _MAX_REPORTED_CALLS
        if omitted > 0:
            lines.append(f"- {omitted} more")
        lines.append("Check the current state before repeating any of them.")
        return "\n".join(lines)


def _summary(call: ToolCall) -> str:
    arguments = ", ".join(
        f"{name}={_shorten(json.dumps(to_dict(value), ensure_ascii=False), _MAX_ARGUMENT_CHARS)}"
        for name, value in call.arguments.items()
    )
    return _shorten(f"{call.name}({arguments})", _MAX_CALL_CHARS)


def _shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else f"{text[: limit - 3]}..."
