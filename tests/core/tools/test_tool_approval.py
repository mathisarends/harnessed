import asyncio

import pytest

from harnessed import (
    Agent,
    Approvals,
    Decision,
    Inject,
    Plugin,
    ReActLoop,
    ToolContext,
    events,
    tool,
)
from harnessed.events import ApprovalRequestedEvent, ApprovalStatus
from harnessed.models import ApprovalResponse, ModelChunk, ToolCall, ToolStatus
from harnessed.sessions.projections.approvals import ApprovalState
from harnessed.testing import ScriptedModel
from tests._audit import Audit
from tests._clock import AdvancingClock


class Cleanup(Plugin, provides=True):
    def __init__(self):
        super().__init__()
        self.deleted: list[str] = []

    @tool
    async def cleanup(self, *, call: Inject[ToolContext]) -> str:
        if not await call.approve("Delete 3 generated files?"):
            return "kept the files"
        self.deleted.append(call.call.id)
        return "deleted"


def _calls(count: int) -> list:
    steps = [[ModelChunk(tool_call=ToolCall("cleanup", {}, f"c{i}"))] for i in range(count)]
    return [*steps, "done"]


async def test_a_tool_asks_the_configured_approver_mid_call():
    tools = Cleanup()
    answers = iter([Decision.DENY, ApprovalResponse(Decision.ALLOW, remember=True)])
    approvals = Approvals(default=Decision.ALLOW, approver=lambda request: next(answers))
    model = ScriptedModel(_calls(3))
    async with Agent(model=model, approvals=approvals, plugins=[tools]).session() as session:
        session_audit = Audit(session)
        result = await session.run("clean up")
        assert [r.text for _, r in result.tool_calls] == ["kept the files", "deleted", "deleted"]
        requests = [e for e in session_audit.events if isinstance(e, ApprovalRequestedEvent)]
        assert [e.scope for e in requests] == ["tool-call"] * 3
        assert requests[-1].grant_id is not None
        assert tools.deleted == []
        active = session.scope[Cleanup]
        assert active.deleted == ["c1", "c2"]


async def test_a_stream_consumer_answers_a_tool_approval():
    tools = Cleanup()
    model = ScriptedModel(_calls(1))
    async with Agent(
        model=model, plugins=[tools], approvals=Approvals(default=Decision.ALLOW)
    ).session() as session:
        async with session.stream("clean up") as run_stream:
            async for event in run_stream:
                if isinstance(event, events.ApprovalNeededEvent):
                    assert event.reason == "Delete 3 generated files?"
                    await session.approvals.allow(event.request_id)
        assert tools.deleted == []
        active = session.scope[Cleanup]
        assert active.deleted == ["c0"]


@pytest.mark.parametrize("transport", ["callback", "stream"])
async def test_approval_waits_do_not_consume_tool_execution_time(
    transport, monkeypatch: pytest.MonkeyPatch
):
    effects = []
    loop = asyncio.get_running_loop()
    clock = AdvancingClock(loop)

    class Work(Plugin):
        @tool
        async def work(self, *, context: Inject[ToolContext]) -> str:
            if await context.approve("first") and await context.approve("second"):
                effects.append("work")
            return "done"

    async def respond(request):
        await clock.advance(8)
        return Decision.ALLOW

    with monkeypatch.context() as patch:
        patch.setattr(  # smelt: ignore[tests/unbounded-wait] -- Offsets keep real-time progress.
            loop, "time", clock.time
        )
        async with Agent(
            model=ScriptedModel([[ModelChunk(tool_call=ToolCall("work"))], "done"]),
            loop=ReActLoop(tool_timeout_seconds=4),
            approvals=Approvals(
                default=Decision.ALLOW,
                approver=respond if transport == "callback" else None,
                timeout_seconds=10,
            ),
            plugins=[Work()],
        ).session() as session:
            audit = Audit(session)
            async with asyncio.timeout(25):
                if transport == "callback":
                    result = await session.run("work")
                else:
                    async with session.stream("work") as stream:
                        async for event in stream:
                            if isinstance(event, events.ApprovalNeededEvent):
                                await clock.advance(8)
                                await session.approvals.allow(event.request_id)
                        result = await stream.result()
            assert effects == ["work"]
            assert result.tool_calls[0][1].status is ToolStatus.OK
            assert len(ApprovalState(audit.events).records) == 2


async def test_approval_resumes_the_remaining_execution_budget_without_resetting_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    effects = []
    loop = asyncio.get_running_loop()
    clock = AdvancingClock(loop)

    class Work(Plugin):
        @tool(timeout_seconds=10)
        async def work(self, *, context: Inject[ToolContext]) -> str:
            await clock.advance(4)
            await context.approve("permission")
            await clock.advance(7)
            effects.append("work")
            return "done"

    async def respond(request):
        await clock.advance(20)
        return Decision.ALLOW

    with monkeypatch.context() as patch:
        patch.setattr(  # smelt: ignore[tests/unbounded-wait] -- Offsets keep real-time progress.
            loop, "time", clock.time
        )
        async with Agent(
            model=ScriptedModel([[ModelChunk(tool_call=ToolCall("work"))], "done"]),
            approvals=Approvals(default=Decision.ALLOW, approver=respond),
            plugins=[Work()],
        ).session() as session:
            audit = Audit(session)
            async with asyncio.timeout(40):
                result = await session.run("work")
            assert effects == []
            assert result.tool_calls[0][1].status is ToolStatus.TIMEOUT
            assert [record.decision for record in ApprovalState(audit.events).records] == [
                Decision.ALLOW
            ]


async def test_run_cancellation_still_interrupts_a_suspended_tool_budget():
    asked = asyncio.Event()
    stopped = asyncio.Event()

    class Work(Plugin):
        @tool
        async def work(self, *, context: Inject[ToolContext]) -> str:
            await context.approve("permission")
            pytest.fail("Cancelled approval allowed execution")

    async def respond(request):
        asked.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    async with Agent(
        model=ScriptedModel([[ModelChunk(tool_call=ToolCall("work"))]]),
        approvals=Approvals(default=Decision.ALLOW, approver=respond),
        plugins=[Work()],
    ).session() as session:
        audit = Audit(session)
        async with asyncio.timeout(3):
            run = await session.submit("work")
            await asked.wait()
            await run.cancel()
            result = await run.result()
        assert not result.completed and stopped.is_set()
        assert not session.approvals.pending
        assert (
            ApprovalState(audit.events).records[-1].resolution.status is ApprovalStatus.INTERRUPTED
        )


async def test_a_parallel_approval_wait_does_not_suspend_other_tools():
    class Work(Plugin):
        @tool(parallel=True)
        async def approved(self, *, context: Inject[ToolContext]) -> str:
            await context.approve("permission")
            return "approved"

        @tool(parallel=True)
        async def slow(self) -> str:
            await asyncio.sleep(1)
            pytest.fail("Parallel tool escaped its execution timeout")

    async def respond(request):
        await asyncio.sleep(0.08)
        return Decision.ALLOW

    async with Agent(
        model=ScriptedModel(
            [
                [
                    ModelChunk(tool_call=ToolCall("approved")),
                    ModelChunk(tool_call=ToolCall("slow")),
                ],
                "done",
            ]
        ),
        loop=ReActLoop(tool_timeout_seconds=0.04),
        approvals=Approvals(default=Decision.ALLOW, approver=respond),
        plugins=[Work()],
    ).session() as session:
        async with asyncio.timeout(3):
            result = await session.run("work")
        assert [receipt.status for _, receipt in result.tool_calls] == [
            ToolStatus.OK,
            ToolStatus.TIMEOUT,
        ]


async def test_nested_approval_waits_preserve_the_suspended_execution_budget():
    class Work(Plugin):
        @tool(timeout_seconds=0.04)
        async def work(self, *, context: Inject[ToolContext]) -> str:
            assert await context.approve("outer")
            return "approved"

    async def respond(request):
        if request.reason == "outer":
            await session.approvals.request(request.call, "inner", scope="nested")
        await asyncio.sleep(0.08)
        return Decision.ALLOW

    async with Agent(
        model=ScriptedModel([[ModelChunk(tool_call=ToolCall("work"))], "done"]),
        approvals=Approvals(default=Decision.ALLOW, approver=respond),
        plugins=[Work()],
    ).session() as session:
        audit = Audit(session)
        async with asyncio.timeout(3):
            result = await session.run("work")
        assert result.tool_calls[0][1].status is ToolStatus.OK
        assert [record.decision for record in ApprovalState(audit.events).records] == [
            Decision.ALLOW,
            Decision.ALLOW,
        ]


async def test_background_approval_cannot_suspend_its_parent_tasks_execution():
    stopped = asyncio.Event()

    class Work(Plugin):
        @tool(timeout_seconds=0.04)
        async def work(self, *, context: Inject[ToolContext]) -> str:
            question = asyncio.create_task(context.approve("permission"))
            try:
                await asyncio.sleep(1)
            finally:
                question.cancel()
                await asyncio.gather(question, return_exceptions=True)
            pytest.fail("Background approval suspended the parent tool")

    async def respond(request):
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    async with Agent(
        model=ScriptedModel([[ModelChunk(tool_call=ToolCall("work"))], "done"]),
        approvals=Approvals(default=Decision.ALLOW, approver=respond),
        plugins=[Work()],
    ).session() as session:
        async with asyncio.timeout(3):
            result = await session.run("work")
        assert result.tool_calls[0][1].status is ToolStatus.TIMEOUT
        assert stopped.is_set() and not session.approvals.pending
