from __future__ import annotations

import asyncio
import json
import math
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from hashlib import sha256

from harnessed.events import SubagentLinkedEvent, SubagentStartedEvent, SubagentStatus
from harnessed.kernel import PluginScope
from harnessed.models import InputOrigin, ToolResult, ToolStatus, UserMessage, to_dict
from harnessed.sessions import ChildRun, ChildSession, SessionState
from harnessed.sessions.hooks import SessionAborting, SessionClosing
from harnessed.sessions.projections import delegation_runs
from harnessed.tools import ToolError

from .answers import ChildAnswer
from .contracts import ChildLimits, ChildSessionFactory, DelegationRequest
from .execution import ChildExecution, ChildParent


class ChildAdmission:
    def __init__(self, children: tuple[ChildSession, ...]) -> None:
        self.limits = ChildLimits()
        self._calls = {run.call_id for run in delegation_runs(children)}
        self._slots = asyncio.Condition()
        self._active = 0

    async def configure(self, scope: PluginScope, limits: ChildLimits) -> None:
        previous = self.limits
        await self._set_limits(limits)
        scope.effect(lambda: self._set_limits(previous))

    def admit(self, started: SubagentStartedEvent) -> ChildLimits:
        if started.call_id in self._calls:
            raise ToolError("This delegation is already starting")
        if len(self._calls) >= self.limits.max_calls:
            raise ToolError("Subagent call limit reached for this session")
        self._calls.add(started.call_id)
        return self.limits.for_run(started.requested_token_budget)

    async def _set_limits(self, limits: ChildLimits) -> None:
        async with self._slots:
            self.limits = limits
            self._slots.notify_all()

    @asynccontextmanager
    async def slot(self) -> AsyncGenerator[None]:
        async with self._slots:
            await self._slots.wait_for(lambda: self._active < self.limits.max_parallel)
            self._active += 1
        try:
            yield
        finally:
            async with self._slots:
                self._active -= 1
                self._slots.notify_all()


class ChildSessionSupervisor:
    def __init__(
        self,
        parent: ChildParent,
        agents: Mapping[str, ChildSessionFactory],
        admission: ChildAdmission,
        *,
        answer: ChildAnswer | None = None,
    ) -> None:
        self.parent = parent
        self.admission = admission
        self.agents = agents
        self._answer = answer
        self._tool_output = answer.identity if answer is not None else None
        self.closed = False
        self._executions: dict[str, ChildExecution] = {}
        self._drivers: set[ChildExecution] = set()
        self._draining = False
        parent.scope.effect(self.aclose)
        parent.scope.on(SessionAborting, self._aborting)
        parent.scope.on(SessionClosing, self._closing)

    async def delegate(self, agent: str, request: DelegationRequest) -> ToolResult:
        child = await self._start(agent, request, background=False)
        execution = self._executions.get(child.id)
        if child.status is not SubagentStatus.RUNNING or execution is None:
            return _result(child)
        try:
            receipt = await asyncio.shield(execution.completion)
        except asyncio.CancelledError:
            await execution.cancel(notify=False)
            raise
        if isinstance(receipt, Exception):
            raise receipt
        return _result(self._run(child.id, child.call_id))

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

    async def aclose(self) -> None:
        self.closed = True
        await self._drain()

    async def _aborting(self, _event: SessionAborting) -> None:
        await self._drain()

    async def _closing(self, _event: SessionClosing) -> None:
        await self.aclose()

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
        state = self._initial_state(started, previous)
        limits = self.admission.admit(started)
        execution = ChildExecution(
            self.parent,
            self.agents[agent],
            started,
            limits,
            self.admission.slot(),
            origin=origin,
            state=state,
            answer=self._answer,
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
    ) -> tuple[SubagentStartedEvent, SubagentLinkedEvent]:
        parent = self.parent.link
        depth = parent.depth + 1 if parent is not None else 1
        limit = self.admission.limits.max_depth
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
        started = SubagentStartedEvent(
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
            tool_output=self._tool_output,
        )
        origin = SubagentLinkedEvent(
            self.parent.id,
            previous.turn_id if previous else turn.id,
            previous.call_id if previous else call_id,
            agent,
            depth,
            limit,
        )
        return started, origin

    def _initial_state(
        self, started: SubagentStartedEvent, previous: ChildSession | None
    ) -> SessionState | None:
        if previous is None:
            return self.parent.fork_conversation(started.call_id) if started.fork else None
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

    def _replayed(self, started: SubagentStartedEvent) -> ChildRun | None:
        for child in self.parent.children:
            for run in child.runs:
                if run.call_id != started.call_id:
                    continue
                same_mode = (run is not child) == started.followup
                same_child = not started.followup or run.id == started.child_session_id
                if not (_same_delegation(run, started) and same_mode and same_child):
                    raise ToolError(
                        "Delegation call ID was already used with a different agent or task, "
                        "run mode, output or token budget"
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
            cancellations = [item.cancel(notify=False) for item in pending]
            drained = asyncio.gather(*cancellations)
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
        if child is None or child.tool_output != self._tool_output:
            raise ToolError(f"Unknown child session {child_id!r} for this parent")
        return child


def _same_delegation(run: ChildRun, started: SubagentStartedEvent) -> bool:
    same_work = run.agent == started.agent and run.task == started.task
    same_mode = (
        run.fork == started.fork
        and run.background == started.background
        and run.tool_output == started.tool_output
    )
    same_budget = run.requested_token_budget == started.requested_token_budget
    return same_work and same_mode and same_budget


def _validate_timeout(timeout_seconds: float) -> None:
    if not math.isfinite(timeout_seconds) or not 0 <= timeout_seconds <= 3600:
        raise ToolError("Timeout must be between 0 and 3600 seconds")


def _result(receipt: ChildRun) -> ToolResult:
    match receipt.status:
        case SubagentStatus.COMPLETED:
            status = ToolStatus.OK
        case SubagentStatus.TIMED_OUT:
            status = ToolStatus.TIMEOUT
        case SubagentStatus.CANCELLED:
            status = ToolStatus.CANCELLED
        case _:
            status = ToolStatus.ERROR
    if receipt.tool_output is None:
        return _view(receipt, status)
    if status is not ToolStatus.OK:
        return ToolResult(f"Agent {receipt.agent} ended with status {receipt.status}", status)
    if not receipt.text.strip():
        return ToolResult.error(f"Agent {receipt.agent} returned no answer")
    return ToolResult(receipt.text)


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
