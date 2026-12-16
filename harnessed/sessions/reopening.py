from collections.abc import Sequence
from dataclasses import dataclass
from typing import NamedTuple, Self

from harnessed.errors import SessionFormatError
from harnessed.models import AssistantMessage, ToolCall, ToolMessage, ToolStatus, UserMessage

from .checkpoint import StoredMessage, TurnCheckpoint


class CompletedTool(NamedTuple):
    call: ToolCall
    status: ToolStatus


@dataclass(frozen=True)
class RestoredTurn:
    """Join the checkpoint to its stored messages once, in position order.

    Call IDs can be reused by later model responses. Resolve each result against
    its own batch before moving on to the next response.
    """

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
        """Never guess which actions are safe to run from mismatched documents."""
        latest = self.checkpoint.latest
        if pending and (latest is None or latest.outcome is not None or latest.reply is None):
            raise SessionFormatError("Pending tool calls require an open step with a reply")
        if latest is None:
            return
        answer = self.answers[-1]
        if latest.reply is None:
            if answer is not None or latest.calls:
                raise SessionFormatError("The checkpoint is missing the latest reply")
            return
        if answer is None or answer.id != latest.reply.message_id or latest.request is None:
            raise SessionFormatError("The stored reply does not match the latest step")
        expected = {call.id for call in latest.calls if not call.finished}
        progress = [call.id for call in latest.calls]
        if expected != pending.keys() or progress != [call.id for call in answer.tool_calls]:
            raise SessionFormatError("Stored tool results do not match the pending calls")
