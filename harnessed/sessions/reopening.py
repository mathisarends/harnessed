from collections.abc import Sequence
from dataclasses import dataclass
from typing import NamedTuple, Self

from harnessed.errors import SessionFormatError
from harnessed.models import (
    AssistantMessage,
    StopReason,
    ToolCall,
    ToolMessage,
    ToolStatus,
    UserMessage,
)

from .checkpoint import StoredMessage, TurnCheckpoint


class CompletedTool(NamedTuple):
    call: ToolCall
    status: ToolStatus


@dataclass(frozen=True, slots=True)
class RestoredTurn:
    checkpoint: TurnCheckpoint
    answers: tuple[AssistantMessage | None, ...]
    completed_tools: tuple[CompletedTool, ...]
    latest_user_text: str

    @classmethod
    def load(cls, turn: TurnCheckpoint, stored: Sequence[StoredMessage]) -> Self:
        starts = [step.start for step in turn.earlier]
        latest = turn.latest
        if latest is not None:
            if latest.number != len(starts) + 1:
                raise SessionFormatError("Stored steps must be consecutive")
            starts.append(latest.start)
        answers: list[AssistantMessage | None] = [None] * len(starts)
        completed: list[CompletedTool] = []
        calls: dict[str, ToolCall] = {}
        text = ""
        index = -1
        for row in stored:
            if row.turn_id != turn.start.turn_id:
                continue
            while index + 1 < len(starts) and starts[index + 1] <= row.position:
                index += 1
            match row.message:
                case AssistantMessage() as answer if index >= 0:
                    answers[index] = answer
                    calls = {call.id: call for call in answer.tool_calls}
                case ToolMessage() as result if result.tool_call_id in calls:
                    completed.append(CompletedTool(calls.pop(result.tool_call_id), result.status))
                case UserMessage() as user if row.is_input:
                    text = user.text
        restored = cls(turn, tuple(answers), tuple(completed), text)
        restored._validate_latest(calls)
        return restored

    def _validate_latest(self, pending: dict[str, ToolCall]) -> None:
        latest = self.checkpoint.latest
        replied = latest is not None and latest.outcome is None and latest.reply is not None
        if pending and not replied:
            raise SessionFormatError("Pending tool calls require an open step with a reply")
        if latest is None:
            return
        answer = self.answers[-1]
        if latest.reply is None:
            if answer is not None or latest.calls:
                raise SessionFormatError("The checkpoint is missing the latest reply")
            return
        reply = latest.reply
        if (
            answer is None
            or answer.id != reply.message_id
            or reply.local_tools != (latest.request is None)
        ):
            raise SessionFormatError("The stored reply does not match the latest step")
        if reply.local_tools:
            if reply.interrupted or reply.stop_reason is not StopReason.TOOL_CALLS:
                raise SessionFormatError("A local decision requires a complete tool batch")
            if not answer.tool_calls or answer.content or answer.reasoning:
                raise SessionFormatError("A local decision requires a tool-only reply")
            if latest.accepted or latest.rejected:
                raise SessionFormatError("A local decision cannot carry an output verdict")
        expected = {call.id for call in latest.calls if not call.finished}
        progress = [call.id for call in latest.calls]
        if expected != pending.keys() or progress != [call.id for call in answer.tool_calls]:
            raise SessionFormatError("Stored tool results do not match the pending calls")
