from dataclasses import replace

from harnessed.context.meter import ContextState
from harnessed.context.tokens import TokenCounter, count_request
from harnessed.errors import ConfigError
from harnessed.events import CompactionAppliedEvent
from harnessed.models import Model, ModelRequest, SystemMessage
from harnessed.sessions.state import summary_message

from .notes import FittedNotes
from .plan import CompactionPlan
from .settings import CompactionSettings
from .summarizer import CompactionContext


class SummaryAttempts:
    def __init__(
        self,
        template: CompactionAppliedEvent,
        base: ModelRequest,
        plan: CompactionPlan,
        *,
        settings: CompactionSettings,
        counter: TokenCounter,
        state: ContextState,
    ) -> None:
        self.counter = counter
        self.best: tuple[CompactionAppliedEvent, ModelRequest] | None = None
        self.ceiling = 0
        self._template = template
        self._base = base
        self._plan = plan
        self._settings = settings
        self._state = state
        self._feasible_target: int | None = None

    @property
    def imported(self) -> bool:
        return self._plan.includes_imported_history

    async def measure_room(self, model: Model) -> bool:
        target = self._template.target_tokens
        window = self._state.context_window
        base_tokens = await count_request(self.counter, self._base)
        hard_room = None if window is None else window - self._state.reserve_tokens - base_tokens
        limits = [
            value
            for value in (
                self._settings.max_summary_tokens,
                model.info.max_output,
                model.settings.max_tokens,
                hard_room,
                model.info.context_window if hard_room is None else None,
            )
            if value is not None
        ]
        if target is not None and target > base_tokens:
            self._feasible_target = target
            limits.append(target - base_tokens)
        elif not limits and target is not None:
            limits.append(target)
        if not limits:
            raise ConfigError(
                "Compaction needs a finite budget; configure max_summary_tokens or a context window"
            )
        self.ceiling = min(limits)
        return self.ceiling >= 1

    def context(self, request: ModelRequest) -> CompactionContext:
        plan = self._plan
        summaries = plan.summary_ids | {f"compaction:{self._template.id}"}
        summarized = plan.message_ids - plan.outdated_ids
        replaced = summaries | plan.outdated_ids
        return CompactionContext(
            tuple(message for message in request.messages if message.id in summarized),
            tuple(
                message
                for message in self._base.messages
                if not isinstance(message, SystemMessage) and message.id not in summaries
            ),
            tuple(
                message
                for message in request.messages
                if isinstance(message, SystemMessage) and message.id not in replaced
            ),
            self._state,
            self._template.target_tokens,
        )

    async def accept(self, text: str, notes: FittedNotes) -> bool:
        applied, candidate = await self._measure(text, notes)
        after = applied.after_tokens
        size = self.counter.count_text(applied.summary)
        allowed = self._allowed(size, after)
        smallest = self._state.input_tokens if self.best is None else self.best[0].after_tokens
        if allowed and after < smallest:
            self.best = applied, candidate
        target = self._feasible_target
        excess = max(size - self.ceiling, 0 if target is None else after - target)
        if allowed and excess <= 0:
            return True
        self.ceiling = max(1, min(self.ceiling - 1, size - max(excess, 1)))
        return False

    def _allowed(self, size: int, after: int) -> bool:
        limit = self._settings.max_summary_tokens
        if limit is not None and size > limit:
            return False
        return not self.imported or self._fits_window(after)

    async def _measure(
        self, text: str, notes: FittedNotes
    ) -> tuple[CompactionAppliedEvent, ModelRequest]:
        combined = notes.prefix + text
        if notes.keys and self.counter.count_text(combined) <= self.ceiling:
            applied = replace(self._template, summary=combined, accepted_note_keys=notes.keys)
            candidate = with_summary(self._base, applied)
            after = await count_request(self.counter, candidate)
            target = self._feasible_target
            if (
                after < self._template.before_tokens
                and self._fits_window(after)
                and (target is None or after <= target)
            ):
                return replace(applied, after_tokens=after), candidate
        applied = replace(self._template, summary=text)
        candidate = with_summary(self._base, applied)
        after = await count_request(self.counter, candidate)
        return replace(applied, after_tokens=after), candidate

    def _fits_window(self, after: int) -> bool:
        window = self._state.context_window
        return window is None or after + self._state.reserve_tokens <= window


def with_summary(request: ModelRequest, applied: CompactionAppliedEvent) -> ModelRequest:
    summary = summary_message(applied, position=applied.through)
    messages = tuple(
        summary if message.id == summary.id else message for message in request.messages
    )
    return replace(request, messages=messages)
