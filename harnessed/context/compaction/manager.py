import asyncio
import inspect
import logging
import math
from copy import copy
from dataclasses import dataclass, replace
from uuid import uuid4

from pydantic import ConfigDict, TypeAdapter

from harnessed.context.meter import ContextState, measure_context
from harnessed.context.tokens import CalibratedTokenCounter, TokenCounter, count_request
from harnessed.errors import ConfigError, ContextLengthExceeded, DeclarationError, RecordError
from harnessed.events import (
    CompactionAppliedEvent,
    CompactionFinishedEvent,
    CompactionOutcome,
    CompactionStartedEvent,
    ModelUsageRecordedEvent,
)
from harnessed.kernel import Bail, Scope
from harnessed.models import (
    Model,
    ModelInfo,
    ModelRequest,
    ModelUsage,
    SupportsNativeCompaction,
    ToolRequirement,
    ToolRequirementMode,
    UsagePurpose,
    sum_usage,
)
from harnessed.models.hooks import PriceUsage
from harnessed.output.contracts import without_output
from harnessed.sessions.log import SessionLog
from harnessed.sessions.state import summary_message
from harnessed.tools import ToolRegistry
from harnessed.tracing import Span, span

from .attempts import SummaryAttempts, with_summary
from .batches import SummaryBudgetExhausted
from .conversation import ConversationSummarizer
from .notes import CompactionNotes, PrepareCompaction
from .plan import CompactionPlan
from .settings import CompactionPolicy, CompactionSettings
from .summarizer import (
    CompactionRequest,
    ModelSummarizer,
    Summarizer,
    Summary,
    SummaryError,
    request_within,
)

logger = logging.getLogger(__name__)
_TRIGGER_RESULT_ADAPTER = TypeAdapter(
    bool, config=ConfigDict(strict=True, hide_input_in_errors=True)
)
_MAX_KEPT_USER_SHARE = 0.1


@dataclass(frozen=True, slots=True)
class DeferCompaction(Bail[bool]):
    state: ContextState


class CompactionManager:
    def __init__(self, scope: Scope, session_log: SessionLog) -> None:
        self.scope = scope
        self._session_log = session_log
        self._lock = asyncio.Lock()
        self._retry_after_turns = 0
        self._deferred = False
        self._retry_after_step: tuple[str, int] | None = None
        self._retry_through = 0
        self._recovery_request: ModelRequest | None = None

    async def prepare(
        self, request: ModelRequest, *, model: Model, server_request: ModelRequest | None = None
    ) -> ModelRequest:
        self._recovery_request = None
        if CompactionPolicy not in self.scope:
            return request
        if server_request is None:
            return await self._prepare_summary(request, model, self.scope[CompactionPolicy])
        state = await self.state(server_request, model=model)
        if state.ratio is None or state.ratio <= 1:
            self._recovery_request = request
            return server_request
        _, compacted = await self.compact(request, model=model)
        return compacted

    async def state(self, request: ModelRequest, *, model: Model) -> ContextState:
        return await self._state(request, model, self.scope[TokenCounter])

    async def recover(self, request: ModelRequest, *, model: Model) -> bool:
        if self._recovery_request is not None:
            request = self._recovery_request
            self._recovery_request = None
        applied, _ = await self.compact(request, model=model)
        return applied is not None

    async def compact(
        self, request: ModelRequest, *, model: Model, force: bool = True
    ) -> tuple[CompactionAppliedEvent | None, ModelRequest]:
        async with self._lock:
            policy = self.scope.get(CompactionPolicy)
            settings = policy.settings if policy is not None else CompactionSettings()
            plan = CompactionPlan.of(self._session_log, keep_last_steps=settings.keep_last_steps)
            if plan is None:
                return None, request
            if not force and self._backing_off(plan):
                return None, request
            counter = self.scope[TokenCounter]
            if isinstance(counter, CalibratedTokenCounter):
                counter = copy(counter)
            state = await self._state(request, model, counter)
            if await self._defer(state, force=force):
                return None, request
            target = _target(settings, state)
            size = state.input_tokens if target is None else min(state.input_tokens, target)
            kept_tokens = min(settings.keep_user_tokens, math.floor(size * _MAX_KEPT_USER_SHARE))
            plan = plan.keeping_user_messages(kept_tokens, counter)
            compaction_id = uuid4().hex
            outcome = CompactionOutcome.FAILED
            after = None
            try:
                await self._session_log.publish(
                    CompactionStartedEvent(
                        compaction_id,
                        before_tokens=state.input_tokens,
                        context_window=state.context_window,
                        reserve_tokens=state.reserve_tokens,
                        target_tokens=target,
                    )
                )
                applied, compacted = await self._apply(
                    request,
                    plan,
                    settings,
                    compaction_id=compaction_id,
                    model=model,
                    counter=counter,
                    state=state,
                    target=target,
                    policy=policy,
                )
                outcome = (
                    CompactionOutcome.APPLIED
                    if applied is not None
                    else CompactionOutcome.DISCARDED
                )
                after = applied.after_tokens if applied is not None else state.input_tokens
                return applied, compacted
            except SummaryBudgetExhausted:
                outcome = CompactionOutcome.DISCARDED
                return None, request
            except asyncio.CancelledError:
                outcome = CompactionOutcome.CANCELLED
                raise
            finally:
                committed = self._session_log.last(CompactionAppliedEvent)
                if committed is not None and committed.id == compaction_id:
                    outcome = CompactionOutcome.APPLIED
                    after = committed.after_tokens
                await self._session_log.publish(
                    CompactionFinishedEvent(
                        compaction_id,
                        outcome,
                        before_tokens=state.input_tokens,
                        after_tokens=after,
                        context_window=state.context_window,
                        reserve_tokens=state.reserve_tokens,
                        target_tokens=target,
                    )
                )

    async def _prepare_summary(
        self, request: ModelRequest, model: Model, policy: CompactionPolicy
    ) -> ModelRequest:
        state = await self.state(request, model=model)
        _target(policy.settings, state)
        decision = policy.trigger(state)
        if inspect.isawaitable(decision):
            if inspect.iscoroutine(decision):
                decision.close()
            raise DeclarationError("Compaction triggers must return a synchronous boolean")
        due = _TRIGGER_RESULT_ADAPTER.validate_python(decision)
        over_budget = state.ratio is not None and state.ratio > 1
        if not due and not over_budget:
            return request
        _, compacted = await self.compact(request, model=model, force=over_budget)
        return compacted

    async def _defer(self, state: ContextState, *, force: bool) -> bool:
        if force or self._deferred:
            self._deferred = False
            return False
        requested = await self.scope.dispatch(DeferCompaction(state))
        self._deferred = requested is True
        return self._deferred

    async def _state(
        self, request: ModelRequest, model: Model, counter: TokenCounter
    ) -> ContextState:
        return await measure_context(
            request, model=model, counter=counter, scope=self.scope, log=self._session_log
        )

    async def _apply(
        self,
        request: ModelRequest,
        plan: CompactionPlan,
        settings: CompactionSettings,
        *,
        compaction_id: str,
        model: Model,
        counter: TokenCounter,
        state: ContextState,
        target: int | None,
        policy: CompactionPolicy | None,
    ) -> tuple[CompactionAppliedEvent | None, ModelRequest]:
        template = CompactionAppliedEvent(
            plan.through,
            "",
            preserve_inputs=plan.preserve_inputs,
            id=compaction_id,
            policy="Compaction" if policy is not None else "manual",
            before_tokens=state.input_tokens,
            after_tokens=state.input_tokens,
            context_window=state.context_window,
            reserve_tokens=state.reserve_tokens,
            target_tokens=target,
        )
        placeholder = summary_message(template, position=plan.through)
        base = replace(request, messages=plan.merge(request, placeholder))
        conversation = await self._conversation(request, plan, model)
        with span(
            "harnessed.compaction",
            scope=self.scope,
            session_id=self._session_log.id,
            through=plan.through,
        ) as trace:
            best = None
            if policy is not None and policy.native and conversation.messages:
                best = await self._compact_natively(
                    template, base, conversation, model=model, counter=counter, trace=trace
                )
            if best is None:
                attempts = SummaryAttempts(
                    template, base, plan, settings=settings, counter=counter, state=state
                )
                best = await self._summarize_history(
                    request, conversation, attempts, model=model, policy=policy, trace=trace
                )
        if self._session_log.last(CompactionAppliedEvent) is not plan.previous:
            return None, request
        if best is None or best[0].after_tokens >= state.input_tokens:
            self._backoff(plan)
            return None, request
        await self._session_log.append(best[0])
        return best

    async def _conversation(
        self, request: ModelRequest, plan: CompactionPlan, model: Model
    ) -> ModelRequest:
        requirement = request.tool_requirement
        if requirement.mode is not ToolRequirementMode.NONE:
            requirement = ToolRequirement.auto()
        conversation = replace(
            without_output(request),
            messages=plan.conversation(request),
            tool_requirement=requirement,
        )
        registry = self.scope.get(ToolRegistry)
        if registry is not None:
            conversation = registry.prepare_search(
                conversation,
                scope=self.scope,
                provides_hints=model.info.provides_tool_search_hints,
            )
        return await self._session_log.resolve_request(conversation)

    async def _compact_natively(
        self,
        template: CompactionAppliedEvent,
        base: ModelRequest,
        conversation: ModelRequest,
        *,
        model: Model,
        counter: TokenCounter,
        trace: Span,
    ) -> tuple[CompactionAppliedEvent, ModelRequest] | None:
        if not isinstance(model, SupportsNativeCompaction) or not model.supports_native_compaction:
            return None
        ledger = self._session_log.active_budget
        try:
            response = await request_within(ledger, model.compact, conversation, counter=counter)
        except ContextLengthExceeded:
            return None
        usage = response.usage
        await self._record_usage(
            usage, model=model.info, trace=trace, total=None, prepaid=ledger is not None
        )
        message = response.message
        applied = replace(template, summary=message.text, provider_state=message.provider_state)
        candidate = with_summary(base, applied)
        after = await count_request(counter, candidate)
        written = usage.output_tokens - (usage.reasoning_tokens or 0)
        unreadable = max(0, written - counter.count_text(message.text))
        return replace(applied, after_tokens=after + unreadable), candidate

    async def _summarize_history(
        self,
        request: ModelRequest,
        conversation: ModelRequest,
        attempts: SummaryAttempts,
        *,
        model: Model,
        policy: CompactionPolicy | None,
        trace: Span,
    ) -> tuple[CompactionAppliedEvent, ModelRequest] | None:
        selected = policy.model if policy is not None and policy.model is not None else model
        if not await attempts.measure_room(selected):
            return None
        notes = CompactionNotes()
        await self.scope.dispatch(PrepareCompaction(request, notes=notes))
        context = attempts.context(request)
        summarizer = self._summarizer(conversation, attempts, policy=policy, selected=selected)
        usage: ModelUsage | None = None
        for attempt in range(2):
            fitted = notes.fit(attempts.counter, attempts.ceiling)
            text, usage = await self._summarize(
                summarizer,
                CompactionRequest(context, fitted.summary_tokens),
                trace=trace,
                usage=usage,
            )
            if text is None:
                if attempt == 0 and isinstance(summarizer, ModelSummarizer):
                    summarizer = self._transcript_summarizer(
                        selected,
                        attempts,
                        policy=policy,
                        batch_history=isinstance(summarizer, ConversationSummarizer),
                        generation_allowance=fitted.summary_tokens * 2,
                    )
                continue
            if await attempts.accept(text, fitted):
                break
        return attempts.best

    def _summarizer(
        self,
        conversation: ModelRequest,
        attempts: SummaryAttempts,
        *,
        policy: CompactionPolicy | None,
        selected: Model,
    ) -> Summarizer:
        if policy is not None and policy.summarizer is not None:
            return policy.summarizer
        if not conversation.messages or (policy is not None and policy.model is not None):
            return self._transcript_summarizer(selected, attempts, policy=policy)
        return ConversationSummarizer(
            selected,
            conversation,
            prompt=policy.prompt if policy is not None else None,
            counter=attempts.counter,
            budget=self._session_log.active_budget,
        )

    def _transcript_summarizer(
        self,
        selected: Model,
        attempts: SummaryAttempts,
        *,
        policy: CompactionPolicy | None,
        batch_history: bool = False,
        generation_allowance: int | None = None,
    ) -> ModelSummarizer:
        return ModelSummarizer(
            selected,
            prompt=policy.prompt if policy is not None else None,
            counter=attempts.counter,
            generation_allowance=generation_allowance,
            batch_history=batch_history or attempts.imported,
            budget=self._session_log.active_budget,
        )

    async def _summarize(
        self,
        summarizer: Summarizer,
        request: CompactionRequest,
        *,
        trace: Span,
        usage: ModelUsage | None,
    ) -> tuple[str | None, ModelUsage | None]:
        prepaid = isinstance(summarizer, ModelSummarizer) and summarizer.budget is not None
        try:
            summary = await summarizer.summarize(request)
        except SummaryBudgetExhausted as error:
            if error.usage is not None and isinstance(summarizer, ModelSummarizer):
                await self._record_usage(
                    error.usage, model=summarizer.model.info, trace=trace, total=usage, prepaid=True
                )
            raise
        except SummaryError as error:
            usage = await self._record_usage(
                error.usage, model=error.model, trace=trace, total=usage, prepaid=prepaid
            )
            if not error.truncated:
                raise
            return None, usage
        if not isinstance(summary, Summary):
            raise DeclarationError("Summarizer must return Summary")
        if summary.usage is not None:
            usage = await self._record_usage(
                summary.usage, model=summary.model, trace=trace, total=usage, prepaid=prepaid
            )
        if not isinstance(summary.text, str) or not summary.text.strip():
            raise RecordError("Summarizer returned an empty summary")
        return summary.text.strip(), usage

    async def _record_usage(
        self,
        usage: ModelUsage,
        *,
        model: ModelInfo | None,
        trace: Span,
        total: ModelUsage | None,
        prepaid: bool,
    ) -> ModelUsage:
        purpose = UsagePurpose.COMPACTION
        priced = await self.scope.dispatch(PriceUsage(usage, model, purpose), default=lambda: usage)
        ledger = self._session_log.active_budget
        if not prepaid and ledger is not None:
            ledger.record(priced.total_tokens)
        total = priced if total is None else sum_usage((total, priced))
        trace.set_attribute("usage", total)
        await self._session_log.append(
            ModelUsageRecordedEvent(priced, purpose=purpose, model=model)
        )
        return total

    def _backing_off(self, plan: CompactionPlan) -> bool:
        if self._session_log.closed_turn_count >= self._retry_after_turns:
            return False
        if self._retry_after_step is None or plan.through <= self._retry_through:
            return True
        turn_id, closed_steps = self._retry_after_step
        current = self._session_log.open_turn
        if current is None or current.id != turn_id:
            return True
        return sum(step.closed for step in current.steps) < closed_steps

    def _backoff(self, plan: CompactionPlan) -> None:
        current = self._session_log.open_turn
        self._retry_after_turns = self._session_log.closed_turn_count + 2
        self._retry_through = plan.through
        self._retry_after_step = (
            (current.id, sum(step.closed for step in current.steps) + 2)
            if current is not None
            else None
        )
        logger.warning(
            "Compaction did not reduce context; "
            "retry after two more turns or steps in the active turn"
        )


def _target(settings: CompactionSettings, state: ContextState) -> int | None:
    if settings.target_ratio is not None:
        if state.context_window is None:
            raise ConfigError(
                "Ratio compaction targets require a known or configured context window"
            )
        return math.floor(state.context_window * settings.target_ratio)
    return settings.target_tokens
