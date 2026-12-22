from dataclasses import replace
from typing import Annotated, override

from pydantic import Field

from harnessed.events import StepOutcome
from harnessed.kernel import needs
from harnessed.models import AssistantMessage, Model, ModelRequest, ToolMessage
from harnessed.sessions import HistoryEntry, HistoryStep
from harnessed.sessions.history import match_history
from harnessed.sessions.log import SessionLog
from harnessed.sessions.state import instruction_updates

from .config import BudgetedContext, ContextConfig


class CurrentStateConfig(ContextConfig):
    past_steps: Annotated[int, Field(ge=0)] = 0


_DEFAULTS = CurrentStateConfig()


class CurrentState(BudgetedContext[CurrentStateConfig]):
    _log = needs(SessionLog)

    def __init__(
        self,
        *,
        past_steps: int = _DEFAULTS.past_steps,
        max_tokens: int | None = _DEFAULTS.max_tokens,
        max_tool_output_chars: int = _DEFAULTS.max_tool_output_chars,
        reserve_tokens: int = _DEFAULTS.reserve_tokens,
    ) -> None:
        super().__init__(
            config=CurrentStateConfig(
                past_steps=past_steps,
                max_tokens=max_tokens,
                max_tool_output_chars=max_tool_output_chars,
                reserve_tokens=reserve_tokens,
            )
        )

    @property
    def past_steps(self) -> int:
        return self.config.past_steps

    @override
    async def prepare(self, request: ModelRequest, *, model: Model) -> ModelRequest:
        step = self._log.current_turn().steps[-1]
        past = self._log.completed_steps[-self.past_steps :] if self.past_steps else ()
        entries = self._log.history_entries()
        instructions = {entry.position for entry in instruction_updates(entries).values()}
        rejected = _answer_with_results(entries, self._rejected_answer(request), turn=step.turn_id)
        kept = rejected | instructions
        messages = tuple(
            message
            for message, entry in match_history(request.messages, entries)
            if entry is None
            or _visible(entry, past, turn=step.turn_id, step=step.number, kept=kept)
        )
        return replace(request, messages=messages)

    def _rejected_answer(self, request: ModelRequest) -> str | None:
        if request.output_schema is None:
            return None
        earlier = self._log.current_turn().steps[:-1]
        latest = next((s for s in reversed(earlier) if s.reason is StepOutcome.COMPLETED), None)
        rejected = latest.rejected if latest is not None else ()
        return rejected[0].message_id if rejected else None


def _answer_with_results(
    entries: tuple[HistoryEntry, ...], message_id: str | None, *, turn: str
) -> frozenset[int]:
    positions: set[int] = set()
    calls: set[str] = set()
    for entry in entries:
        message = entry.message
        if entry.turn_id != turn:
            continue
        match message:
            case AssistantMessage() if message.id == message_id:
                positions.add(entry.position)
                calls.update(call.id for call in message.tool_calls)
            case ToolMessage() if message.tool_call_id in calls:
                positions.add(entry.position)
            case _:
                pass
    return frozenset(positions)


def _visible(
    entry: HistoryEntry,
    past: tuple[HistoryStep, ...],
    *,
    turn: str,
    step: int,
    kept: frozenset[int],
) -> bool:
    if entry.position in kept:
        return True
    if entry.turn_id != turn or entry.instructions is not None:
        return False
    if entry.observation is not None:
        return entry.observation.step == step
    if entry.is_input:
        return True
    return any(batch.start <= entry.position < batch.boundary for batch in past)
