import asyncio
from contextlib import asynccontextmanager
from typing import NamedTuple

import pytest

from harnessed import Agent, Approvals, Inject, Plugin, RunResult, Session, ToolContext, tool
from harnessed.errors import SessionClosed, SessionStateError
from harnessed.events import (
    ControlState,
    SessionControlChangedEvent,
    ToolCallFinishedEvent,
    TurnOutcome,
)
from harnessed.models import Decision, ModelChunk, ToolCall
from harnessed.sessions.control import SessionControl, SessionStatus
from harnessed.testing import ScriptedModel, call
from tests._audit import Audit


async def wait(awaitable):
    return await asyncio.wait_for(awaitable, 3)


async def wait_stopping(session):
    async with asyncio.timeout(3):
        while session.status is not SessionStatus.STOPPING:
            await session.control._changed.wait()


class GatedModel(ScriptedModel):
    def __init__(self, responses):
        super().__init__(responses)
        self.started, self.release, self.closed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    @asynccontextmanager
    async def stream(self, request):
        async with super().stream(request) as stream:
            if len(self.requests) == 1:
                try:
                    self.started.set()
                    await self.release.wait()
                    yield stream
                finally:
                    self.closed.set()
            else:
                yield stream


@pytest.mark.parametrize("phase", ["model", "tools"])
async def test_pause_waits_for_a_whole_step_and_resume_keeps_its_turn(phase):
    started, release = asyncio.Event(), asyncio.Event()
    active, executed = [], []

    class Tools(Plugin):
        @tool(readonly=True, parallel=True)
        async def work(self, index: int) -> str:
            active.append(index)
            if phase == "tools":
                if len(active) == 3:
                    started.set()
                await release.wait()
            executed.append(index)
            return str(index)

    calls = [ToolCall("work", {"index": n}) for n in range(3)]
    replies = [[ModelChunk(tool_call=c) for c in calls], "first done", "second done"]
    model = GatedModel(replies) if phase == "model" else ScriptedModel(replies)
    if phase == "model":
        started, release = model.started, model.release
    async with Agent(model=model, plugins=[Tools()]).session() as session:
        session_audit = Audit(session)
        first = asyncio.create_task(session.run("first"))
        await wait(started.wait())
        pause = asyncio.create_task(session.pause())
        await asyncio.sleep(0)
        assert not pause.done() and session.status is SessionStatus.RUNNING
        second = asyncio.create_task(session.run("second"))
        await asyncio.sleep(0)
        release.set()
        await wait(pause)
        assert session.status is SessionStatus.PAUSED
        assert not first.done() and not second.done() and len(model.requests) == 1
        returned = [e.call_id for e in session_audit.events if isinstance(e, ToolCallFinishedEvent)]
        assert returned == [c.id for c in calls] and sorted(executed) == [0, 1, 2]
        await session.pause()
        await session.resume()
        assert (await wait(first)).text == "first done"
        assert (await wait(second)).text == "second done"
        await wait(session.wait_until_idle())
        assert [len(t.steps) for t in session_audit.turns] == [2, 1]
        assert session.status is SessionStatus.IDLE


class WaitingRuns(NamedTuple):
    running: asyncio.Task[RunResult[None]]
    queued: asyncio.Task[RunResult[None]]


async def start_a_run_and_queue_another(session: Session, model: GatedModel) -> WaitingRuns:
    running = asyncio.create_task(session.run("first"))
    await wait(model.started.wait())
    queued = asyncio.create_task(session.run("queued"))
    await asyncio.sleep(0)
    return WaitingRuns(running, queued)


async def assert_queued_run_discarded_and_session_reusable(
    session: Session,
    session_audit: Audit,
    model: GatedModel,
    *,
    queued: asyncio.Task[RunResult[None]],
) -> None:
    assert (await wait(queued)).outcome is TurnOutcome.DISCARDED
    assert model.closed.is_set() and session.status is SessionStatus.IDLE
    assert not session.inbox.pending
    prefix = session_audit.events
    await session.stop()
    await session.abort()
    await session.resume()
    assert session_audit.events == prefix
    assert (await session.run("new task")).text == "fresh task"


async def test_stop_finishes_the_step_and_discards_waiting_runs():
    model = GatedModel(["a complete step", "fresh task"])
    async with Agent(model=model).session() as session:
        session_audit = Audit(session)
        runs = await start_a_run_and_queue_another(session, model)
        terminate = asyncio.create_task(session.stop())
        await asyncio.sleep(0)
        await wait_stopping(session)
        assert session.status is SessionStatus.STOPPING and not terminate.done()
        assert not model.closed.is_set()
        model.release.set()
        await wait(terminate)
        result = await wait(runs.running)
        assert result.outcome is TurnOutcome.STOPPED
        assert result.text == "a complete step"
        await assert_queued_run_discarded_and_session_reusable(
            session, session_audit, model, queued=runs.queued
        )


async def test_abort_cancels_the_step_and_discards_waiting_runs():
    model = GatedModel(["a complete step", "fresh task"])
    async with Agent(model=model).session() as session:
        session_audit = Audit(session)
        runs = await start_a_run_and_queue_another(session, model)
        terminate = asyncio.create_task(session.abort())
        await asyncio.sleep(0)
        await wait(terminate)
        result = await wait(runs.running)
        assert result.outcome is TurnOutcome.ABORTED
        assert result.text == ""
        await assert_queued_run_discarded_and_session_reusable(
            session, session_audit, model, queued=runs.queued
        )


async def test_abort_overtakes_a_graceful_stop_without_repeated_cancellation():
    model = GatedModel(["never delivered"])
    async with Agent(model=model).session() as session:
        running = asyncio.create_task(session.run("task"))
        await wait(model.started.wait())
        stopping = asyncio.create_task(session.stop())
        await asyncio.sleep(0)
        await wait_stopping(session)
        assert not stopping.done()
        await wait(asyncio.gather(session.abort(), session.abort()))
        await wait(stopping)
        assert (await wait(running)).outcome is TurnOutcome.ABORTED
        assert session.status is SessionStatus.IDLE


@pytest.mark.parametrize("phase", ["tools", "approval"])
async def test_abort_drains_tools_or_approvals_and_repairs_outstanding_calls(phase):
    started, closed = asyncio.Event(), asyncio.Event()
    contexts = []

    class Tools(Plugin):
        @tool(readonly=phase != "approval")
        async def work(self, call: Inject[ToolContext]) -> str:
            contexts.append(call)
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                closed.set()
            return "never"

    async def approve(request):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            closed.set()
        return Decision.ALLOW

    async with Agent(
        model=ScriptedModel([call("work")]),
        approvals=Approvals(default=Decision.ASK, approver=approve),
        plugins=[Tools()],
    ).session() as session:
        session_audit = Audit(session)
        running = asyncio.create_task(session.run("task"))
        await wait(started.wait())
        await wait(session.abort())
        assert (await wait(running)).outcome is TurnOutcome.ABORTED
        assert closed.is_set() and all(c.signal.is_set() for c in contexts)
        assert not session.approvals.pending
        results = [e.result for e in session_audit.events if isinstance(e, ToolCallFinishedEvent)]
        assert len(results) == 1 and results[0].is_error and "aborted" in results[0].content


@pytest.mark.parametrize("immediate", [False, True])
async def test_termination_can_preserve_waiting_runs_as_separate_turns(immediate):
    model = GatedModel(["first", "second"])
    async with Agent(model=model).session() as session:
        session_audit = Audit(session)
        first = asyncio.create_task(session.run("first"))
        await wait(model.started.wait())
        second = asyncio.create_task(session.run("second"))
        await asyncio.sleep(0)
        operation = session.abort if immediate else session.stop
        stopping = asyncio.create_task(operation(keep_inbox=True))
        await asyncio.sleep(0)
        model.release.set()
        await wait(stopping)
        assert (await wait(first)).outcome in (TurnOutcome.STOPPED, TurnOutcome.ABORTED)
        await session.resume()
        assert (await wait(second)).text == "second"
        assert len(session_audit.turns) == 2 and all(t.closed for t in session_audit.turns)


async def test_pause_and_wait_until_idle_block_until_resume_and_reject_after_close():
    async with Agent(model=ScriptedModel(["done"])).session() as session:
        await session.pause()
        await session.pause()
        assert session.status is SessionStatus.PAUSED
        with pytest.raises(SessionStateError, match=r"call resume\(\) before run"):
            await session.run("rejected")
        assert not session.inbox.pending
        handle = await session.submit("queued")
        run = asyncio.create_task(handle.result())
        idle = asyncio.create_task(session.wait_until_idle())
        await asyncio.sleep(0)
        assert not run.done() and not idle.done()
        await session.resume()
        await wait(idle)
        assert (await wait(run)).text == "done"
    assert session.status is SessionStatus.CLOSED
    for method in (
        session.pause,
        session.resume,
        session.stop,
        session.abort,
        session.wait_until_idle,
    ):
        with pytest.raises(SessionClosed):
            await method()
    with pytest.raises(SessionClosed):
        await session.run("closed")


async def test_control_service_rejects_self_waits_and_abort_before_runner_starts():
    class Tools(Plugin):
        @tool(readonly=True)
        async def work(self, control: Inject[SessionControl]) -> str:
            for method in (control.pause, control.stop, control.abort, control.wait_until_idle):
                with pytest.raises(RuntimeError, match="own control boundary"):
                    await method()
            return "done"

    model = ScriptedModel([call("work"), "done"])
    async with Agent(model=model, plugins=[Tools()]).session() as session:
        await session.submit("discard before the task starts")
        await session.abort()
        assert not session.inbox.pending and session.status is SessionStatus.IDLE
        assert (await session.run("real task")).text == "done"


@pytest.mark.parametrize("state, keep_inbox", [("unknown", False), ("paused", True), ("active", 1)])
def test_invalid_control_events_cannot_enter_the_log(state, keep_inbox):
    with pytest.raises(ValueError):
        SessionControlChangedEvent(state, keep_inbox)


async def test_cancelling_a_stop_caller_does_not_cancel_the_step():
    model = GatedModel(["completed step"])
    async with Agent(model=model).session() as session:
        run = asyncio.create_task(session.run("task"))
        await wait(model.started.wait())
        stop = asyncio.create_task(session.stop())
        await wait_stopping(session)
        stop.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(stop, timeout=5)
        assert not model.closed.is_set()
        model.release.set()
        assert (await wait(run)).outcome is TurnOutcome.STOPPED
        await wait(session.wait_until_idle())


async def test_resume_from_a_durable_pause_listener_does_not_deadlock():
    async with Agent(model=ScriptedModel(["done"])).session() as session:

        async def resume(event):
            if event.state == ControlState.PAUSED:
                await session.resume()

        session.scope.on(SessionControlChangedEvent, resume)
        await wait(session.pause())
        assert session.status is SessionStatus.IDLE
        assert (await session.run("task")).text == "done"
