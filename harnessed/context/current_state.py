from dataclasses import replace
from typing import Annotated, override

from pydantic import Field

from harnessed.events import Output, StepOutcome
from harnessed.kernel import needs
from harnessed.models import AssistantMessage, Model, ModelRequest, ToolMessage
from harnessed.sessions import HistoryEntry, HistoryStep
from harnessed.sessions.history import match_history
from harnessed.sessions.log import SessionLog

from .config import BudgetedContext, ContextConfig


class CurrentStateConfig(ContextConfig):
    past_steps: Annotated[int, Field(ge=0)] = 0


_DEFAULTS = CurrentStateConfig()


class CurrentState(BudgetedContext[CurrentStateConfig]):
    """Send the active turn's inputs and only this step's observations.

    Include up to ``past_steps`` completed model steps from this turn, keeping
    each assistant message with all its tool results. An output correction also
    sees the rejected answer with its validation feedback. The session retains
    the full history. A source must supply a self-contained snapshot each
    step that needs it.
    """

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
        """Select history without undoing request hooks or changing the session."""
        step = self._log.current_turn().steps[-1]
        past = self._log.completed_steps[-self.past_steps :] if self.past_steps else ()
        entries = self._log.history_entries()
        rejected = _answer_with_results(entries, self._rejected_answer(request), turn=step.turn_id)
        messages = tuple(
            message
            for message, entry in match_history(request.messages, entries)
            if entry is None
            or _visible(entry, past, turn=step.turn_id, step=step.number, rejected=rejected)
        )
        return replace(request, messages=messages)

    def _rejected_answer(self, request: ModelRequest) -> str | None:
        """The message ID of the answer this request corrects, if it is an output correction."""
        if request.output_schema is None:
            return None
        earlier = self._log.current_turn().steps[:-1]
        latest = next((s for s in reversed(earlier) if s.reason is StepOutcome.COMPLETED), None)
        events = latest.events if latest is not None else ()
        failure = next((e for e in events if isinstance(e, Output.ValidationFailedEvent)), None)
        return failure.message_id if failure is not None else None


def _answer_with_results(
    entries: tuple[HistoryEntry, ...], message_id: str | None, *, turn: str
) -> frozenset[int]:
    """Positions of an assistant message in this turn and of all its tool results."""
    positions: set[int] = set()
    calls: set[str] = set()
    for entry in entries:
        message = entry.message
        if entry.turn_id != turn:
            continue
        # Tool results follow their assistant message in conversation order.
        if isinstance(message, AssistantMessage) and message.id == message_id:
            positions.add(entry.position)
            calls.update(call.id for call in message.tool_calls)
        elif isinstance(message, ToolMessage) and message.tool_call_id in calls:
            positions.add(entry.position)
    return frozenset(positions)


def _visible(
    entry: HistoryEntry,
    past: tuple[HistoryStep, ...],
    *,
    turn: str,
    step: int,
    rejected: frozenset[int],
) -> bool:
    if entry.message.id == "system":
        return True
    if entry.turn_id != turn:
        return False
    if entry.observation is not None:
        return entry.observation.step == step
    if entry.is_input or entry.position in rejected:
        return True
    return any(batch.start <= entry.position < batch.boundary for batch in past)
