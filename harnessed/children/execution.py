from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from dataclasses import dataclass, replace
from time import time
from typing import TYPE_CHECKING
from uuid import uuid4

from harnessed.context.tool_output_limit import ToolOutputLimit
from harnessed.errors import SessionStateError
from harnessed.events import (
    ApprovalRequestedEvent,
    ApprovalResolvedEvent,
    ChildActivity,
    ChildReport,
    ChildReportState,
    ChildRuntimeState,
    ModelRequestedEvent,
    RecordedEvent,
    StepEndedEvent,
    SubagentApprovalRequestedEvent,
    SubagentFinishedEvent,
    SubagentLinkedEvent,
    SubagentMessageSentEvent,
    SubagentStartedEvent,
    SubagentStatus,
    SubagentUpdatedEvent,
    ToolCallFinishedEvent,
    ToolCallRequestedEvent,
    ToolExecutionFinishedEvent,
    ToolExecutionStartedEvent,
    ToolProgressEvent,
    TurnEndedEvent,
    TurnStartedEvent,
)
from harnessed.models import (
    ApprovalResponse,
    InputOrigin,
    ModelUsage,
    StopReason,
    ToolCall,
    UserMessage,
)
from harnessed.models.model import sum_usage
from harnessed.models.values import to_dict
from harnessed.sessions import ParentLink
from harnessed.sessions.budgets import TokenLedger
from harnessed.sessions.hooks import SessionAppended
from harnessed.tools import ToolError

from .contracts import ChildLimits, ChildRuntime, ChildSessionFactory, ChildSessionRequest

if TYPE_CHECKING:
    from harnessed.kernel import PluginScope, Scope
    from harnessed.sessions import ChildSession, SessionContext, SessionState
    from harnessed.sessions.control import SessionControl

logger = logging.getLogger(__name__)


class ChildParent:
    """The parent-session operations that child supervision needs.

    Plugins never receive the application Session. This view records child
    events, routes approvals, steers notifications into the parent inbox and
    fails the parent after an owned child driver breaks; it cannot run turns,
    mount plugins or close the parent.
    """

    def __init__(
        self, session: SessionContext, control: SessionControl, scope: Scope | PluginScope
    ) -> None:
        self.log = session.log
        self.approvals = session.approvals
        self.control = control
        self._inbox = session.inbox
        self._scope = scope

    @property
    def id(self) -> str:
        return self.log.id

    @property
    def children(self) -> tuple[ChildSession, ...]:
        return self.log.children

    @property
    def link(self) -> ParentLink | None:
        """The parent's own delegation link when it is itself a child session."""
        return self.log.parent

    @property
    def preview_limit(self) -> int:
        """Notification preview size, following the currently selected output limit."""
        return min(4096, self._scope[ToolOutputLimit].max_chars // 2)

    async def steer(self, content: str, budget: TokenLedger) -> None:
        message = UserMessage(content, origin=InputOrigin.SUBAGENT)
        self.log.bind_notification(message.id, budget)
        await self._inbox.steer(message)


class ParentApprover:
    def __init__(self, parent: ChildParent, child_id: str, agent: str) -> None:
        self.parent = parent
        self._child_id = child_id
        self.agent = agent

    async def ask(self, request: ApprovalRequestedEvent) -> ApprovalResponse:
        call = ToolCall(
            request.call.name,
            request.call.arguments,
            id=f"{self._child_id}-{request.request_id}",
        )
        await self.parent.log.append(
            SubagentApprovalRequestedEvent(self._child_id, request.request_id, call.id)
        )
        response = await self.parent.approvals.request_response(
            call,
            f"Subagent {self.agent} ({self._child_id}): {request.reason}",
            scope=f"subagent:{self._child_id}:{request.scope}",
            identity=request.identity,
            human=request.human,
            execution=request.execution,
        )
        # Grants remain parent-owned so revocation takes effect on the next request.
        return replace(response, remember=False)


@dataclass
class StatusRequest:
    id: str
    completion: asyncio.Future[ChildReport]
    notify_late: bool = False


class ChildExecution:
    """One session-owned driver, with correlated reports and bounded observation."""

    def __init__(
        self,
        parent: ChildParent,
        factory: ChildSessionFactory,
        started: SubagentStartedEvent,
        limits: ChildLimits,
        slots: asyncio.Semaphore,
        *,
        origin: SubagentLinkedEvent,
        state: SessionState | None,
    ) -> None:
        self.parent = parent
        self.factory = factory
        # A queued child can open after its parent has already begun a new turn.
        self._parent_budget = parent.log.budget
        self.started = started
        self.limits = limits
        self.origin = origin
        self.state = state
        self._previous_runs: set[str] = set()
        self.slots = slots
        loop = asyncio.get_running_loop()
        self.admitted: asyncio.Future[Exception | None] = loop.create_future()
        self.completion: asyncio.Future[SubagentFinishedEvent | Exception] = loop.create_future()
        self.task: asyncio.Task[None] | None = None
        self.child: ChildRuntime | None = None
        self.runtime = ChildRuntimeState(
            step_limit=limits.max_steps, token_budget=limits.token_budget
        )
        self.request: StatusRequest | None = None
        self._messages: list[UserMessage] = []
        self._tools: dict[str, str] = {}
        self._calls: dict[str, str] = {}
        self._approvals: set[str] = set()
        self._report_lock = asyncio.Lock()
        self._running = False
        self._ready = False
        self._run_id: str | None = None
        self._stop_reason: StopReason | None = None
        self._accepting = True
        self._cancelled = False
        self._notify = started.background

    async def run(self) -> None:
        self._running = True
        status = SubagentStatus.FAILED
        text = "Child session failed to start"
        try:
            await self._admit()
            async with asyncio.timeout(self.limits.timeout_seconds), self.slots:
                status, text = await self._execute()
        except asyncio.CancelledError:
            status = SubagentStatus.CANCELLED
            text = "Delegation cancelled"
        except TimeoutError:
            status = SubagentStatus.TIMED_OUT
            self._stop_reason = StopReason.TIMEOUT
            text = "Delegation timed out"
        except Exception as exc:
            # Report arbitrary model or plugin failures in the child's terminal receipt.
            logger.exception("Subagent %s failed", self.started.agent)
            status = SubagentStatus.FAILED
            text = f"Subagent failed: {type(exc).__name__}"
        finally:
            self._accepting = False
            # Receipt persistence is owned work too; cancellation must not strand its waiters.
            finishing = asyncio.create_task(self._finish(status, text, self.child))
            while not finishing.done():
                with contextlib.suppress(asyncio.CancelledError):
                    await asyncio.shield(finishing)
            finishing.result()

    async def cancel(self, *, notify: bool = True) -> None:
        self._notify = self._notify and notify
        self._cancelled = True
        task = self.task
        if task is None:
            return
        if self._running and not task.done() and not task.cancelling():
            task.cancel()
        # A queued task must enter run() before it can record its cancellation.
        cancelled = False
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled = True
        task.result()
        if cancelled:
            raise asyncio.CancelledError

    async def send(self, message: UserMessage) -> None:
        if not self._accepting:
            raise ToolError("Child task has finished; use followup to start another run")
        await self.parent.log.append(
            SubagentMessageSentEvent(self.started.child_session_id, message)
        )
        await self.parent.log.flush()
        await self._deliver(message)

    async def status(self, timeout_seconds: float) -> None:
        async with self._report_lock:
            if self.completion.done() or not self._accepting:
                return
            request = self.request
            if request is None or request.completion.done():
                request = StatusRequest(uuid4().hex, asyncio.get_running_loop().create_future())
                self.request = request
                await self._update(
                    replace(
                        self.runtime,
                        report=ChildReport(request.id, ChildReportState.PENDING),
                    )
                )
                await self._deliver(
                    UserMessage(
                        json.dumps(
                            {
                                "type": "subagent.status.request",
                                "request_id": request.id,
                                "instruction": "Call answer_status(request_id, message) with "
                                "completed work, current work and blockers. "
                                "Then continue the original task. "
                                "This request is not a new task and must not end your task.",
                            }
                        ),
                        origin=InputOrigin.SUBAGENT,
                    )
                )
        try:
            await asyncio.wait((request.completion,), timeout=timeout_seconds)
        finally:
            if not request.completion.done():
                request.notify_late = True

    async def answer(self, request_id: str, text: str) -> None:
        request = self.request
        if request is None or request.id != request_id or request.completion.done():
            raise ToolError("No pending status request with that ID")
        if not text.strip():
            raise ToolError("Status report must not be empty")
        # Serialize replies so observers cannot admit a duplicate response while persisting.
        report = ChildReport(request_id, ChildReportState.ANSWERED, text)
        async with self._report_lock:
            if request.completion.done():
                raise ToolError("This status request has already been answered")
            await self._update(replace(self.runtime, report=report))
            await self.parent.log.flush()
            request.completion.set_result(report)
        if request.notify_late:
            await self._notify_parent("subagent.status", to_dict(report))

    async def _finish(
        self,
        status: SubagentStatus,
        text: str,
        child: ChildRuntime | None,
    ) -> None:
        try:
            visible = any(
                item.latest.call_id == self.started.call_id for item in self.parent.children
            )
            if not self.admitted.done():
                self.admitted.set_result(RuntimeError("Child admission interrupted"))
            if visible:
                request = self.request
                if request is not None and not request.completion.done():
                    report = ChildReport(request.id, ChildReportState.UNAVAILABLE)
                    await self._update(replace(self.runtime, report=report))
                    request.completion.set_result(report)
                receipt = SubagentFinishedEvent(
                    self.started.child_session_id,
                    status,
                    text,
                    self._usage(child) if child is not None else ModelUsage(0),
                    run_id=self.started.call_id,
                    stop_reason=self._stop_reason,
                )
                await self.parent.log.append(receipt)
                await self.parent.log.flush()
                self.completion.set_result(receipt)
                if self._notify:
                    await self._notify_parent("subagent.finished", to_dict(receipt))
            else:
                self.completion.set_result(RuntimeError("Child admission failed before start"))
        except Exception as exc:
            # Propagate any driver failure to both the pending submission and parent control.
            if not self.completion.done():
                self.completion.set_result(exc)
            self.parent.control.fail(exc)
        finally:
            self.child = None
            self._messages.clear()
            self._tools.clear()
            self._calls.clear()
            self._approvals.clear()

    async def _deliver(self, message: UserMessage) -> None:
        if self._ready and self.child is not None:
            if not self._accepting:
                raise ToolError("Child task has finished")
            try:
                await self.child.inbox.steer(message, during_run=self._run_id)
            except SessionStateError as exc:
                raise ToolError(
                    "Child task has finished; use followup to start another run"
                ) from exc
        else:
            self._messages.append(message)

    async def _update(self, runtime: ChildRuntimeState) -> None:
        self.runtime = runtime
        await self.parent.log.append(SubagentUpdatedEvent(self.started.child_session_id, runtime))

    async def _admit(self) -> None:
        """Record the start receipt and release the caller waiting for admission."""
        log = self.parent.log
        await log.append(self.started)
        await log.flush()
        await self._update(self.runtime)
        self.admitted.set_result(None)
        if self._cancelled:
            raise asyncio.CancelledError

    async def _execute(self) -> tuple[SubagentStatus, str]:
        request = ChildSessionRequest(
            self.started.child_session_id,
            self.origin,
            ParentApprover(self.parent, self.started.child_session_id, self.started.agent),
            self,
            self.parent.log.store,
            commit_timeout_seconds=self.parent.log.commit_timeout_seconds,
            state=self.state,
            resume=self.started.followup,
            parent_budget=self._parent_budget,
            parallelism=self.limits.max_parallel,
        )
        async with self.factory.child_session(request) as child:
            self._previous_runs = {run.call_id for item in child.children for run in item.runs}
            self.child = child
            remove = child.scope.on(SessionAppended, self._observe)
            try:
                return await self._delegate(child)
            finally:
                self._accepting = False
                await remove()
                # Cancelling a result waiter alone does not stop the child driver.
                await child.abort()
                if self.parent.log.store is None:
                    self.state = child.log.state()

    async def _delegate(self, child: ChildRuntime) -> tuple[SubagentStatus, str]:
        await self._update(replace(self.runtime, activity=ChildActivity.IDLE))
        handle = await child.submit(
            UserMessage(self.started.task, origin=InputOrigin.SUBAGENT),
            max_steps=self.limits.max_steps,
            token_budget=self.limits.token_budget,
        )
        self._run_id = handle.id
        self._ready = True
        await self._deliver_queued()
        result = await handle.result()
        self._stop_reason = result.stop_reason
        if result.stop_reason is StopReason.TIMEOUT:
            return SubagentStatus.TIMED_OUT, result.text
        status = SubagentStatus.COMPLETED if result.completed else SubagentStatus.LIMITED
        return status, result.text

    def _usage(self, child: ChildRuntime) -> ModelUsage:
        descendants = (
            run.usage
            for item in child.children
            for run in item.runs
            if run.call_id not in self._previous_runs
        )
        return sum_usage((child.usage, *descendants))

    async def _deliver_queued(self) -> None:
        """Steer messages sent before the child run existed, stopping at the first rejection."""
        if self._accepting:
            for message in self._messages:
                try:
                    await self._deliver(message)
                except ToolError:
                    break
        self._messages.clear()

    async def _observe(self, event: SessionAppended) -> None:
        if self.child is None:
            return
        record = event.event
        if isinstance(record, ToolProgressEvent):
            await self.parent.log.append(
                ToolProgressEvent(
                    self.started.call_id,
                    f"[{self.started.agent} {self.started.child_session_id}] {record.text}",
                )
            )
        state = self._advance(record)
        if state is None:
            return
        if self._approvals:
            state = replace(state, activity=ChildActivity.WAITING_APPROVAL)
        elif self._tools:
            state = replace(state, activity=ChildActivity.TOOL)
        state = replace(state, active_tools=tuple(self._tools.values()))
        await self._update(state)

    def _advance(self, record: RecordedEvent) -> ChildRuntimeState | None:
        """Track a child record; None when it does not change the observed runtime."""
        state = self.runtime
        match record:
            case TurnStartedEvent(limits=limits):
                state = replace(state, token_budget=limits.token_budget)
            case ModelRequestedEvent():
                state = replace(state, activity=ChildActivity.MODEL)
            case StepEndedEvent():
                state = replace(
                    state,
                    steps_completed=state.steps_completed + 1,
                    activity=ChildActivity.IDLE,
                )
            case ToolCallRequestedEvent(call=call):
                self._calls[call.id] = call.name
                state = replace(state, activity=ChildActivity.IDLE)
            case ToolExecutionStartedEvent(call_id=call_id):
                self._tools[call_id] = self._calls[call_id]
                state = replace(state, activity=ChildActivity.TOOL)
            case ToolExecutionFinishedEvent(call_id=call_id):
                self._tools.pop(call_id, None)
                state = replace(state, activity=ChildActivity.IDLE)
            case ToolCallFinishedEvent(call=call):
                self._tools.pop(call.id, None)
                self._calls.pop(call.id, None)
                state = replace(state, activity=ChildActivity.IDLE)
            case ApprovalRequestedEvent(request_id=request_id):
                self._approvals.add(request_id)
            case ApprovalResolvedEvent(request_id=request_id):
                self._approvals.discard(request_id)
                state = replace(state, activity=ChildActivity.IDLE)
            case ToolProgressEvent(text=text):
                state = replace(state, last_progress=text[:4096], progress_at=time())
            case TurnEndedEvent():
                self._accepting = False
            case _:
                return None
        return state

    async def _notify_parent(self, kind: str, payload: dict[str, object]) -> None:
        control = self.parent.control
        if (
            self._cancelled
            or control.closing
            or control.error is not None
            or self.parent.log.control.stopped
        ):
            return
        # Notifications carry a preview; fetching the full result remains a reviewed tool call.
        payload = dict(payload)
        text = payload.get("text")
        preview_limit = self.parent.preview_limit
        if isinstance(text, str) and len(text) > preview_limit:
            payload["text"] = text[:preview_limit]
            payload["truncated"] = True
        await self.parent.steer(
            json.dumps(
                {
                    "type": kind,
                    "child_id": self.started.child_session_id,
                    "run_id": self.started.call_id,
                    "data": payload,
                }
            ),
            self._parent_budget,
        )
