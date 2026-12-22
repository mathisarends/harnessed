from collections.abc import Sequence
from json import dumps
from textwrap import shorten
from typing import NamedTuple, Self
from uuid import uuid4

from harnessed.errors import LifecycleError
from harnessed.models import (
    AssistantMessage,
    Message,
    ModelChunk,
    ModelResponse,
    ModelUsage,
    StopReason,
    ToolCall,
    ToolMessage,
    ToolStatus,
    UserMessage,
    to_dict,
)
from harnessed.sessions import HistoryEntry
from harnessed.sessions.history import match_history

AUTOPILOT_TOOL = "autopilot"


class PastAction(NamedTuple):
    call: ToolCall
    result: str
    status: ToolStatus


class DecidedStream:
    def __init__(self, call: ToolCall) -> None:
        self.usage = ModelUsage(0, 0, 0, 0, 0, 0.0, cache_write_1h_tokens=0)
        self._call = call
        self._sent = False

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> ModelChunk:
        if self._sent:
            raise StopAsyncIteration
        self._sent = True
        return ModelChunk(tool_call=self._call)

    def response(self) -> ModelResponse:
        if not self._sent:
            raise LifecycleError("Finish the stream before reading its response")
        message = AssistantMessage(tool_calls=(self._call,))
        return ModelResponse(message, self.usage, StopReason.TOOL_CALLS)


def new_call_id() -> str:
    return f"{_CALL_PREFIX}{uuid4().hex}"


def is_autopilot_call(call_id: str) -> bool:
    return call_id.startswith(_CALL_PREFIX)


def latest_message(entries: Sequence[HistoryEntry]) -> Message | None:
    for entry in reversed(entries):
        if entry.observation is None:
            return entry.message
    return None


def report_message(text: str, entries: Sequence[HistoryEntry], *, active: bool) -> UserMessage:
    run = _latest_run(entries)
    messages = [entry.message for entry in reversed(run)]
    actions = past_actions(messages)
    lines = [f"[autopilot] {text}"]
    if actions:
        lines.append("Actions since your last step:")
        lines.extend(_action_line(action) for action in actions)
    lines.append(_CONTINUES if active else _ENDED)
    return UserMessage("\n".join(lines), id=f"{_REPORT_PREFIX}{uuid4().hex}")


def past_actions(messages: Sequence[Message]) -> tuple[PastAction, ...]:
    calls: dict[str, ToolCall] = {}
    actions: list[PastAction] = []
    for message in messages:
        match message:
            case AssistantMessage():
                calls.update((call.id, call) for call in message.tool_calls)
            case ToolMessage() if message.tool_call_id in calls:
                call = calls[message.tool_call_id]
                if call.name == AUTOPILOT_TOOL and message.status is ToolStatus.OK:
                    actions.clear()
                else:
                    actions.append(PastAction(call, message.text, message.status))
            case _:
                pass
    return tuple(actions)


def without_reported_steps(
    messages: tuple[Message, ...], entries: Sequence[HistoryEntry]
) -> tuple[Message, ...]:
    reported: set[int] = set()
    for index, entry in enumerate(entries):
        if entry.message.id.startswith(_REPORT_PREFIX):
            reported.update(step.position for step in _latest_run(entries[:index]))
    return tuple(
        message
        for message, entry in match_history(messages, entries)
        if entry is None or entry.position not in reported
    )


_CALL_PREFIX = "autopilot-"
_REPORT_PREFIX = "autopilot-report-"
_MAX_RESULT_CHARS = 200
_CONTINUES = (
    "Take one step with a tool call and the autopilot continues after it. "
    f"To change its task, call `{AUTOPILOT_TOOL}` again with the complete new task."
)
_ENDED = "The autopilot has stopped. Continue without it or give it a new task."


def _latest_run(entries: Sequence[HistoryEntry]) -> list[HistoryEntry]:
    run: list[HistoryEntry] = []
    for entry in reversed(entries):
        if entry.observation is not None:
            if run:
                run.append(entry)
        elif _by_autopilot(entry.message):
            run.append(entry)
        else:
            break
    return run


def _by_autopilot(message: Message) -> bool:
    match message:
        case AssistantMessage():
            return any(is_autopilot_call(call.id) for call in message.tool_calls)
        case ToolMessage():
            return is_autopilot_call(message.tool_call_id)
        case _:
            return False


def _action_line(action: PastAction) -> str:
    arguments = dumps(to_dict(action.call.arguments), ensure_ascii=False)
    result = shorten(action.result, _MAX_RESULT_CHARS, placeholder=" ...")
    status = "" if action.status is ToolStatus.OK else f" ({action.status})"
    return f"- {action.call.name} {arguments}{status}: {result}"
