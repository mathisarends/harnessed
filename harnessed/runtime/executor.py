from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from typing import NamedTuple

from harnessed.approvals import Approvals
from harnessed.approvals.session import SessionApprovals
from harnessed.context import ToolOutputLimit
from harnessed.errors import ApprovalUnavailable, DeclarationError
from harnessed.events import (
    PolicySource,
    ToolCallFinishedEvent,
    ToolCallRequestedEvent,
    ToolExecutionFinishedEvent,
    ToolExecutionStartedEvent,
    ToolPolicyAppliedEvent,
)
from harnessed.hooks import Denial, ExecuteTool, ReviewToolResult, ToolPolicy
from harnessed.kernel import Scope
from harnessed.models import ApprovalSource, Decision, ToolCall, ToolResult, ToolStatus
from harnessed.models.messages import DenialSource
from harnessed.sessions import SessionContext
from harnessed.sessions.log import SessionLog
from harnessed.sessions.repair import InterruptedActivity
from harnessed.tools import (
    OutputLimit,
    PreparedToolCall,
    ToolChain,
    ToolContexts,
    ToolRegistry,
    ToolScheduler,
    ToolScheduling,
    format_tool_error,
)
from harnessed.tools.freshness import review_scope, validate_reviews
from harnessed.tracing import span

from .early import ExecutionEvent, PendingRead
from .nested import ExecutionSlot, NestedCalls
from .options import StepSettings

_CHAIN_BROKEN = "Skipped because an earlier tool ended this action chain"
_UNKNOWN_OUTCOME = (
    "The session was interrupted while this tool ran. Its outcome is unknown and it may have "
    "taken effect. Check the current state before repeating the action."
)


class EarlierExecution(NamedTuple):
    result: ToolResult
    reviewable: bool


@dataclass(slots=True)
class ToolBatch:  # smelt: ignore[modeling/missing-dataclass-option] -- Workers share the chain flag
    broken: bool = False
    earlier: Mapping[str, EarlierExecution] = field(default_factory=dict)


class ToolExecutor:
    def __init__(
        self,
        scope: Scope,
        log: SessionLog,
        options: StepSettings,
        approvals: SessionApprovals,
        context: SessionContext,
    ) -> None:
        self.scope = scope
        self.log = log
        self.options = options
        self.approvals = approvals
        self.context = context
        self._pending: dict[str, PendingRead] = {}
        self._planned: dict[str, PreparedToolCall] = {}
        self._accepting = False
        self._batch = ToolBatch()
        self._scheduler = ToolScheduler(options.max_parallel_tools)
        self._resources: dict[str, asyncio.Lock] = {}

    @asynccontextmanager
    async def streaming(self, *, enabled: bool) -> AsyncGenerator[None, None]:
        self._accepting = enabled
        self._batch = ToolBatch()
        try:
            yield
        finally:
            await self.discard()

    def offer(self, call: ToolCall) -> None:
        if not self._accepting or call.id in self._planned:
            return
        plan = self._plan(call, None)
        self._planned[call.id] = plan
        if not self._eligible(plan):
            self._accepting = False
            return
        previous = next(reversed(self._pending.values()), None)

        async def attempt() -> tuple[ToolResult, bool]:
            with review_scope():
                return await self._attempt(plan, self._batch)

        read = PendingRead(plan, previous, attempt)
        self._pending[call.id] = read
        read.registered.set()
        if len(self._pending) >= self.options.max_parallel_tools:
            self._accepting = False

    async def run(
        self,
        calls: tuple[ToolCall, ...],
        *,
        results: Mapping[str, ToolResult] | None = None,
        allow_execution: bool = True,
        interrupted: InterruptedActivity | None = None,
    ) -> None:
        if interrupted is not None:
            calls = tuple(call for call in calls if call.id in interrupted.unanswered)
        prefix = tuple(plan.call for plan in self._planned.values())
        if prefix != calls[: len(prefix)] or results:
            await self.discard()
            self._batch = ToolBatch()
        if not calls:
            return
        plans: list[PreparedToolCall] = []
        for call in calls:
            if interrupted is None or call.id not in interrupted.requested:
                await self.log.append(ToolCallRequestedEvent(call))
            if not allow_execution:
                await self.skip(call, "Application actions are disabled in the final step")
                continue
            planned = self._planned.get(call.id)
            plans.append(planned if planned is not None else self._plan(call, results))
        scheduler = self._scheduler
        batch = self._batch if interrupted is None else self._reopened_batch(interrupted)
        for group in scheduler.groups(plans):
            await self._run_group(group, scheduler, batch)

    async def skip(self, call: ToolCall, reason: str) -> None:
        await self.log.append(ToolCallFinishedEvent(call, ToolResult(reason, ToolStatus.SKIPPED)))

    async def invoke(
        self, plan: PreparedToolCall, batch: ToolBatch, slot: ExecutionSlot
    ) -> tuple[ToolResult, bool]:
        with span(
            "harnessed.tool",
            scope=self.scope,
            session_id=self.log.id,
            tool=plan.call.name,
            call_id=plan.call.id,
        ) as current:
            current.set_attribute("input", plan.call)
            result, reviewable = await self.execute(plan, batch, slot)
            current.set_attribute("output", result)
            return result, reviewable

    async def execute(
        self, plan: PreparedToolCall, batch: ToolBatch, slot: ExecutionSlot
    ) -> tuple[ToolResult, bool]:
        call = plan.call
        inner = ToolBatch()
        nested = self._nested_calls(call, inner, slot)
        created = self.scope[ToolContexts].create(call)
        execution = replace(
            created, approval_identity=plan.grant_key, execution=plan.execution, caller=nested
        )
        result: ToolResult | None = None
        reviewable = False
        try:
            retryable = plan.tool is not None and plan.tool.retryable
            await self._record(ToolExecutionStartedEvent(call.id, retryable=retryable))
            validate_reviews()
            async with nested:
                returned = await self.scope.dispatch(
                    ExecuteTool(call, self.context, tool=plan.tool, envelope=plan.envelope),
                    default=lambda: self.scope[ToolRegistry].execute(
                        call,
                        scope=self.scope,
                        call_context=execution,
                        _expected=plan.binding,
                        error_formatter=self.options.error_formatter,
                        default_timeout_seconds=self.options.tool_timeout_seconds,
                    ),
                )
            if not isinstance(returned, ToolResult):
                raise DeclarationError("Tool hooks must return a ToolResult")
            result = returned
            reviewable = True
        except ApprovalUnavailable as exc:
            result = ToolResult.unavailable(str(exc))
        except asyncio.CancelledError:
            execution.signal.set()
            result = ToolResult("Tool execution cancelled", ToolStatus.CANCELLED)
            raise
        except Exception as exc:  # noqa: BLE001 -- A tool failure becomes its durable error result.
            result = ToolResult.error(format_tool_error(call, exc, self.options.error_formatter))
        finally:
            if result is not None:
                stops = plan.tool is not None and plan.tool.chain is ToolChain.STOP_AFTER
                if stops or inner.broken:
                    result = replace(result, break_chain=True)
                if result.break_chain:
                    batch.broken = True
                result = self._account_for_nested(call, result)
                await self._record_receipt(plan, result)
        assert result is not None
        return result, reviewable

    async def discard(self) -> None:
        tasks = [read.task for read in self._pending.values()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._pending.clear()
        self._planned.clear()
        self._accepting = False

    def _eligible(self, plan: PreparedToolCall) -> bool:
        if plan.tool is None or not plan.tool.readonly or not plan.scheduling.parallel:
            return False
        if ToolRegistry.needs_context(plan):
            return False
        keys = set(plan.scheduling.resources)
        return all(
            keys.isdisjoint(read.plan.scheduling.resources) for read in self._pending.values()
        )

    async def _attempt(self, plan: PreparedToolCall, batch: ToolBatch) -> tuple[ToolResult, bool]:
        earlier = batch.earlier.get(plan.call.id)
        if earlier is not None:
            return earlier
        if batch.broken:
            return ToolResult(_CHAIN_BROKEN, ToolStatus.SKIPPED), False
        result = await self._authorize(plan)
        if result is not None:
            return result, False
        keys = sorted(plan.scheduling.resources)
        locks = [self._resources.setdefault(key, asyncio.Lock()) for key in keys]
        slot = ExecutionSlot(self._scheduler.slots, locks)
        async with slot.active():
            if batch.broken:
                return ToolResult(_CHAIN_BROKEN, ToolStatus.SKIPPED), False
            return await self.invoke(plan, batch, slot)

    async def _authorize(self, plan: PreparedToolCall) -> ToolResult | None:
        call = plan.call
        try:
            if plan.error is not None:
                return plan.error
            unavailable = self.scope[ToolRegistry].check_enabled(plan)
            if unavailable is not None:
                return unavailable
            return await self._apply_policy(plan)
        except ApprovalUnavailable as exc:
            await self._record(
                ToolPolicyAppliedEvent(call.id, Decision.DENY, PolicySource.UNAVAILABLE)
            )
            return ToolResult.unavailable(str(exc))
        except Exception as exc:  # noqa: BLE001 -- A policy hook failure becomes the call's error result.
            return ToolResult.error(format_tool_error(call, exc, self.options.error_formatter))

    async def _apply_policy(self, plan: PreparedToolCall) -> ToolResult | None:
        call = plan.call
        previous = self.log.latest_approval(call.id)
        approvals = self.scope.get(Approvals)
        decision = Decision.ALLOW if approvals is None else approvals.decide(plan)
        denial: Denial | None = None
        if decision is not Decision.DENY:
            restriction = await self._restriction(plan)
            if isinstance(restriction, Denial):
                denial = restriction
                decision = Decision.DENY
            else:
                decision = decision.restrict(restriction)
        if decision in (Decision.ASK, Decision.HUMAN):
            pending = self._pending.get(call.id)
            if pending is not None:
                await pending.accepted.wait()
            decision = await self.approvals.request(
                call,
                "Tool policy requested approval",
                human=decision is Decision.HUMAN,
                identity=plan.grant_key,
                execution=plan.execution,
            )
        record = self.log.latest_approval(call.id)
        answered = record is not None and record is not previous
        source = (
            PolicySource.APPROVAL
            if answered and (decision is Decision.ALLOW or record.decision is Decision.DENY)
            else PolicySource.POLICY
        )
        reason = denial.reason if denial is not None else None
        await self._record(ToolPolicyAppliedEvent(call.id, decision, source, reason=reason))
        if decision is not Decision.DENY:
            return None
        if answered and record.decision is Decision.DENY:
            resolution = record.resolution
            if resolution is not None and resolution.source is ApprovalSource.REVIEWER:
                return ToolResult.denied(
                    "Reviewer declined this action", source=DenialSource.REVIEWER
                )
            return ToolResult.denied("User declined this action", source=DenialSource.USER)
        return ToolResult.denied(
            reason if reason is not None else "Denied by policy", source=DenialSource.POLICY
        )

    def _nested_calls(self, parent: ToolCall, batch: ToolBatch, slot: ExecutionSlot) -> NestedCalls:

        async def run(plan: PreparedToolCall) -> ToolResult:
            async with slot.waiting():
                with review_scope():
                    result, reviewable = await self._attempt(plan, batch)
                if reviewable:
                    result = await self._reviewed(replace(plan, output_limit=None), result, batch)
                return result

        return NestedCalls(
            self.log, parent.id, plan=self._plan_nested, run=run, receipt=self._receipt
        )

    def _plan_nested(self, call: ToolCall) -> PreparedToolCall:
        return self._plan(call, None)

    def _account_for_nested(self, call: ToolCall, result: ToolResult) -> ToolResult:
        report = self.log.nested_call_report(call.id) if result.is_error else None
        return result if report is None else result.with_note(report)

    async def _record_receipt(self, plan: PreparedToolCall, result: ToolResult) -> None:
        call_id = plan.call.id
        if call_id in self._pending or self.log.execution_pending(call_id):
            receipt = self._receipt(plan, result)
            await self._record(ToolExecutionFinishedEvent(call_id, receipt))

    def _receipt(self, plan: PreparedToolCall, result: ToolResult) -> ToolResult:
        limit = self._output_limit(plan)
        return limit(result) if limit is not None else result

    async def _record(self, event: ExecutionEvent) -> None:
        read = self._pending.get(event.call_id)
        if read is None:
            await self.log.append(event)
        else:
            await read.record(self.log, event)

    def _plan(self, call: ToolCall, results: Mapping[str, ToolResult] | None) -> PreparedToolCall:
        if results is not None and call.id in results:
            return PreparedToolCall(call, ToolScheduling(), results[call.id])
        try:
            return self.scope[ToolRegistry].plan(call)
        except Exception as exc:  # noqa: BLE001 -- A planning failure answers only its own call.
            error = format_tool_error(call, exc, self.options.error_formatter)
            return PreparedToolCall(call, ToolScheduling(), ToolResult.error(error))

    def _reopened_batch(self, interrupted: InterruptedActivity) -> ToolBatch:
        registry = self.scope[ToolRegistry]
        earlier: dict[str, EarlierExecution] = {}
        for call_id, call in interrupted.unanswered.items():
            receipt = interrupted.receipts.get(call_id)
            if receipt is None:
                continue
            if receipt.status is not ToolStatus.UNKNOWN:
                earlier[call_id] = EarlierExecution(receipt, reviewable=True)
            elif not interrupted.may_repeat(call_id) or not registry.retries_safely(call.name):
                unknown = interrupted.unknown_outcome(call_id, _UNKNOWN_OUTCOME)
                earlier[call_id] = EarlierExecution(unknown, reviewable=False)
        return ToolBatch(interrupted.chain_broken, earlier)

    async def _run_group(
        self, plans: tuple[PreparedToolCall, ...], scheduler: ToolScheduler, batch: ToolBatch
    ) -> None:
        reviewed = [asyncio.Event() for _ in plans]

        async def worker(index: int, plan: PreparedToolCall) -> None:
            try:
                limit = self._output_limit(plan)
                pending = self._pending.get(plan.call.id)
                if pending is None:
                    with review_scope():
                        result, reviewable = await self._attempt(plan, batch)
                else:
                    result, reviewable = await pending.accept(self.log)
                if index:
                    await reviewed[index - 1].wait()
                if reviewable:
                    result = await self._reviewed(plan, result, batch)
                if limit is not None:
                    result = limit(result)
                await self.log.append(ToolCallFinishedEvent(plan.call, result))
            finally:
                reviewed[index].set()

        await scheduler.run(plans, worker)

    def _output_limit(self, plan: PreparedToolCall) -> ToolOutputLimit | None:
        match plan.output_limit:
            case None:
                return None
            case OutputLimit():
                return self.scope[ToolOutputLimit]
            case _:
                return ToolOutputLimit(plan.output_limit)

    async def _restriction(self, plan: PreparedToolCall) -> Decision | Denial:
        restriction = await self.scope.dispatch(
            ToolPolicy(plan.call, self.context, tool=plan.tool, envelope=plan.envelope),
            default=lambda: Decision.ALLOW,
        )
        if not isinstance(restriction, Decision | Denial):
            raise DeclarationError("ToolPolicy hooks must return a Decision or a Denial")
        return restriction

    async def _reviewed(
        self, plan: PreparedToolCall, result: ToolResult, batch: ToolBatch
    ) -> ToolResult:
        reviewed = await self._review(plan, result)
        if result.break_chain and not reviewed.break_chain:
            reviewed = replace(reviewed, break_chain=True)
        if reviewed.break_chain:
            batch.broken = True
        return reviewed

    async def _review(
        self,
        plan: PreparedToolCall,
        result: ToolResult,
    ) -> ToolResult:
        try:
            result = await self.scope.dispatch(
                ReviewToolResult(
                    plan.call,
                    result,
                    self.context,
                    output_limit=plan.output_limit,
                    tool=plan.tool,
                    envelope=plan.envelope,
                ),
                default=lambda: result,
            )
            if not isinstance(result, ToolResult):
                raise DeclarationError("Tool hooks must return a ToolResult")
            return result
        except Exception as exc:  # noqa: BLE001 -- A review hook failure becomes the call's error result.
            return ToolResult.error(format_tool_error(plan.call, exc, self.options.error_formatter))
