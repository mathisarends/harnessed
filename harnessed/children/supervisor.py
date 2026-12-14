from __future__ import annotations

import asyncio
import json
import math
from collections.abc import Mapping
from hashlib import sha256

from harnessed.events import Subagent, SubagentStatus
from harnessed.models import InputOrigin, ToolResult, ToolStatus, UserMessage
from harnessed.models.values import to_dict
from harnessed.sessions import ChildRun, ChildSession, SessionState
from harnessed.sessions.hooks import SessionAborting, SessionClosing
from harnessed.tools import ToolError

from .contracts import ChildLimits, ChildSessionFactory, DelegationRequest
from .execution import ChildExecution, ChildParent


class ChildSessionSupervisor:
    """Own child lifetimes independently of individual coordinator tool waiters."""

    def __init__(
        self,
        parent: ChildParent,
        agents: Mapping[str, ChildSessionFactory],
        limits: ChildLimits,
    ) -> None:
        self.parent = parent
        self.agents = agents
        self.limits = limits
        self.slots = asyncio.Semaphore(limits.max_parallel)
        self.closed = False
        self.calls = {run.call_id for child in parent.children for run in child.runs}
        self._executions: dict[str, ChildExecution] = {}
        self._drivers: set[ChildExecution] = set()
        self._draining = False

    async def delegate(
        self, agent: str, request: DelegationRequest, *, include_metadata: bool = True
    ) -> ToolResult:
        child = await self._start(agent, request, background=False)
        execution = self._executions.get(child.id)
        if child.status is not SubagentStatus.RUNNING or execution is None:
            return _result(child, include_metadata=include_metadata)
        try:
            receipt = await asyncio.shield(execution.completion)
        except asyncio.CancelledError:
            await execution.cancel(notify=False)
            raise
        if isinstance(receipt, Exception):
            raise receipt
        return _result(self._run(child.id, child.call_id), include_metadata=include_metadata)

    async def spawn(self, agent: str, request: DelegationRequest) -> ToolResult:
        child = await self._start(agent, request, background=True)
        return _view(child)

    async def followup(self, child_id: str, request: DelegationRequest) -> ToolResult:
        child = self._child(child_id)
        run = await self._start(child.agent, request, background=True, previous=child)
        return _view(run)

    async def status(self, child_id: str, timeout_seconds: float) -> ToolResult:
        _validate_timeout(timeout_seconds)
        child = self._child(child_id).latest
        execution = self._executions.get(child_id)
        if child.status is SubagentStatus.RUNNING and execution is not None:
            await execution.status(timeout_seconds)
        return _view(self._run(child_id, child.call_id))

    async def send(self, child_id: str, message: str) -> ToolResult:
        child = self._child(child_id).latest
        if not message.strip():
            raise ToolError("A child message must not be empty")
        execution = self._executions.get(child_id)
        if child.status is not SubagentStatus.RUNNING or execution is None:
            raise ToolError("Child task has finished; use followup to start another run")
        await execution.send(UserMessage(message, origin=InputOrigin.SUBAGENT))
        return ToolResult(json.dumps({"child_id": child_id, "accepted": True}))

    async def wait(
        self, child_id: str, timeout_seconds: float, *, run_id: str | None
    ) -> ToolResult:
        _validate_timeout(timeout_seconds)
        child = self._run(child_id, run_id)
        execution = self._executions.get(child_id)
        if child.status is SubagentStatus.RUNNING and execution is not None:
            await asyncio.wait((execution.completion,), timeout=timeout_seconds)
            if execution.completion.done():
                result = execution.completion.result()
                if isinstance(result, Exception):
                    raise result
        return _view(self._run(child_id, child.call_id))

    async def cancel(self, child_id: str) -> ToolResult:
        child = self._child(child_id).latest
        execution = self._executions.get(child_id)
        if child.status is SubagentStatus.RUNNING and execution is not None:
            await execution.cancel()
        return _view(self._run(child_id, child.call_id))

    async def aborting(self, _event: SessionAborting) -> None:
        await self._drain()

    async def closing(self, _event: SessionClosing) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        self.closed = True
        await self._drain()

    async def _start(
        self,
        agent: str,
        request: DelegationRequest,
        *,
        background: bool,
        previous: ChildSession | None = None,
    ) -> ChildRun:
        if self.closed or self._draining:
            raise ToolError("Subagents is closed or aborting")
        if agent not in self.agents:
            raise ToolError(f"Unknown subagent {agent!r}; choose from {', '.join(self.agents)}")
        if not request.task.strip():
            raise ToolError("A subagent task must not be empty")
        started, origin = self._identify(agent, request, background=background, previous=previous)
        existing = self._replayed(started)
        if existing is not None:
            return existing
        if request.call_id in self.calls:
            raise ToolError("This delegation is already starting")
        if self.limits.max_calls is not None and len(self.calls) >= self.limits.max_calls:
            raise ToolError("Subagent call limit reached for this session")
        state = self._initial_state(previous)
        self.calls.add(request.call_id)
        if started.fork:
            try:
                state = await self.parent.fork(agent, request)
            except BaseException:
                # A failing hook must release its reserved call slot before propagation.
                self.calls.discard(request.call_id)
                raise
            if self.closed or self._draining:
                raise ToolError("Subagents is closed or aborting")
        execution = ChildExecution(
            self.parent,
            self.agents[agent],
            started,
            self.limits.for_run(started.requested_token_budget),
            self.slots,
            origin=origin,
            state=state,
        )
        self._executions[started.child_session_id] = execution
        execution.task = asyncio.create_task(
            execution.run(),
            name=f"harnessed:child:{started.child_session_id}",
        )
        self._drivers.add(execution)
        execution.task.add_done_callback(lambda _: self._drivers.discard(execution))
        try:
            error = await asyncio.shield(execution.admitted)
            if error is not None:
                raise error
        except asyncio.CancelledError:
            await execution.cancel(notify=False)
            raise
        return self._run(started.child_session_id, started.call_id)

    def _identify(
        self,
        agent: str,
        request: DelegationRequest,
        *,
        background: bool,
        previous: ChildSession | None,
    ) -> tuple[Subagent.StartedEvent, Subagent.LinkedEvent]:
        parent = self.parent.link
        depth = parent.depth + 1 if parent is not None else 1
        limit = self.limits.max_depth
        if parent is not None:
            limit = min(limit, parent.depth_limit)
        if depth > limit:
            raise ToolError("Subagent depth limit reached")
        turn = self.parent.log.open_turn
        if turn is None:
            raise ToolError("Delegation requires an active parent turn")
        call_id = request.call_id
        digest = sha256(f"{self.parent.id}:{call_id}".encode()).hexdigest()
        child_id = previous.id if previous is not None else f"child-{digest[:48]}"
        started = Subagent.StartedEvent(
            child_id,
            agent,
            request.task,
            turn.id,
            call_id,
            depth,
            background=background,
            fork=request.fork,
            followup=previous is not None,
            requested_token_budget=request.token_budget,
        )
        origin = Subagent.LinkedEvent(
            self.parent.id,
            previous.turn_id if previous else turn.id,
            previous.call_id if previous else call_id,
            agent,
            depth,
            limit,
        )
        return started, origin

    def _initial_state(self, previous: ChildSession | None) -> SessionState | None:
        if previous is None:
            return None
        execution = self._executions.get(previous.id)
        if previous.latest.status is SubagentStatus.RUNNING or (
            execution is not None and not execution.completion.done()
        ):
            raise ToolError("Child is running; use send to steer its current run")
        if self.parent.log.store is not None:
            return None
        if execution is None or execution.state is None or execution.state.parent is None:
            raise ToolError("The original child conversation is unavailable")
        return execution.state

    def _replayed(self, started: Subagent.StartedEvent) -> ChildRun | None:
        for child in self.parent.children:
            for run in child.runs:
                if run.call_id != started.call_id:
                    continue
                if (
                    run.agent != started.agent
                    or run.task != started.task
                    or run.fork != started.fork
                    or run.requested_token_budget != started.requested_token_budget
                    or run.background != started.background
                    or (run is not child) != started.followup
                    or (started.followup and run.id != started.child_session_id)
                ):
                    raise ToolError(
                        "Delegation call ID was already used with a different agent or task, "
                        "run mode or token budget"
                    )
                if not started.background and run.status is SubagentStatus.RUNNING:
                    raise ToolError("This delegation is already running; inspect its child session")
                return run
        return None

    async def _drain(self) -> None:
        self._draining = True
        try:
            pending = tuple(self._drivers)
            if not pending:
                return
            drained = asyncio.gather(*(item.cancel(notify=False) for item in pending))
            cancelled = False
            while not drained.done():
                try:
                    await asyncio.shield(drained)
                except asyncio.CancelledError:
                    cancelled = True
            drained.result()
            if cancelled:
                raise asyncio.CancelledError
        finally:
            self._draining = False

    def _run(self, child_id: str, run_id: str | None) -> ChildRun:
        child = self._child(child_id)
        if run_id is None:
            return child
        for run in child.runs:
            if run.call_id == run_id:
                return run
        raise ToolError(f"Unknown run {run_id!r} for child {child_id!r}")

    def _child(self, child_id: str) -> ChildSession:
        child = next((item for item in self.parent.children if item.id == child_id), None)
        if child is None:
            raise ToolError(f"Unknown child session {child_id!r} for this parent")
        return child


def _validate_timeout(timeout_seconds: float) -> None:
    if not math.isfinite(timeout_seconds) or not 0 <= timeout_seconds <= 3600:
        raise ToolError("Timeout must be between 0 and 3600 seconds")


def _view(child: ChildRun, status: ToolStatus = ToolStatus.OK) -> ToolResult:
    return ToolResult(
        json.dumps(
            {
                "child_id": child.id,
                "run_id": child.call_id,
                "agent": child.agent,
                "status": child.status,
                **to_dict(child.runtime),
                "text": child.text,
                "usage": to_dict(child.usage),
            }
        ),
        status,
    )


def _result(receipt: ChildRun, *, include_metadata: bool) -> ToolResult:
    match receipt.status:
        case SubagentStatus.COMPLETED:
            status = ToolStatus.OK
        case SubagentStatus.TIMED_OUT:
            status = ToolStatus.TIMEOUT
        case SubagentStatus.CANCELLED:
            status = ToolStatus.CANCELLED
        case _:
            status = ToolStatus.ERROR
    if include_metadata:
        return _view(receipt, status)
    return ToolResult(receipt.text, status)
