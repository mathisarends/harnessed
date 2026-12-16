import asyncio
from collections import Counter

import pytest

from harnessed import Agent, Approvals, Plugin, hook, tool
from harnessed.events import ApprovalRequestedEvent
from harnessed.hooks import Next, ReviewToolResult
from harnessed.models import (
    ApprovalResponse,
    Decision,
    ModelChunk,
    ToolCall,
    ToolDefinition,
    ToolMessage,
    ToolResult,
    ToolStatus,
)
from harnessed.testing import ScriptedModel
from harnessed.tools import ToolRegistry, ToolSpec
from tests._crashes import WAIT_SECONDS, CrashingStore, finish

RUNS: Counter[str] = Counter()


class Hang:
    """Block inside the named tool, so the process can die while it runs."""

    def __init__(self, name: str | None = None) -> None:
        self.name = name
        self.reached = asyncio.Event()

    async def act(self, name: str, result: str | ToolResult = "done") -> str | ToolResult:
        RUNS[name] += 1
        if name == self.name:
            self.reached.set()
            await asyncio.Event().wait()
        return result


def _crm(hang: Hang, *, idempotent: bool) -> Plugin:
    class Crm(Plugin):
        """A write whose author either does or does not promise that repeating it is safe."""

        @tool(name="rename", idempotent=idempotent)
        async def rename(self, name: str) -> str:
            return await hang.act("rename", f"renamed to {name}")

        @tool
        async def notify(self) -> str:
            return await hang.act("notify")

        @tool
        async def upload(self) -> ToolResult:
            return await hang.act("upload", ToolResult("upload cancelled", ToolStatus.CANCELLED))

    return Crm()


def _calls(*names: str) -> list[ModelChunk]:
    arguments = {"rename": {"name": "Ada"}}
    return [
        ModelChunk(tool_call=ToolCall(name, arguments.get(name, {}), id=f"{name}-call"))
        for name in names
    ]


def _results(session) -> dict[str, ToolMessage]:
    return {m.tool_call_id: m for m in session.messages if isinstance(m, ToolMessage)}


async def _crash(
    store: CrashingStore, agent: Agent, reached: asyncio.Event, *, resume: bool = False
) -> None:
    async with agent.session(id="s", store=store) as session:
        if resume:
            await session.resume()
        else:
            await session.submit("go")
        await asyncio.wait_for(reached.wait(), WAIT_SECONDS)
        store.die()
    store.restart()


def _ask_for_rename(call: ToolCall) -> Decision | None:
    return Decision.ASK if call.name == "rename" else None


@pytest.fixture(autouse=True)
def _fresh_runs():
    RUNS.clear()


async def test_an_interrupted_write_reports_an_unknown_outcome_after_every_reopening():
    store, first = CrashingStore(), Hang("notify")
    model = ScriptedModel([_calls("notify", "rename"), "finished"])
    await _crash(store, Agent(model=model, plugins=[_crm(first, idempotent=False)]), first.reached)
    second = Hang("rename")
    reopened = Agent(model=model, plugins=[_crm(second, idempotent=False)])
    await _crash(store, reopened, second.reached, resume=True)
    third = Agent(model=model, plugins=[_crm(Hang(), idempotent=False)])
    async with third.session(id="s", store=store) as session:
        completed = {
            item.call.id: item.status for item in session.log.current_turn().completed_tools
        }
        assert completed == {"notify-call": ToolStatus.UNKNOWN}
        await finish(session)
        results = _results(session)
    assert results["notify-call"].status is ToolStatus.UNKNOWN
    assert "outcome is unknown" in results["notify-call"].text
    assert results["rename-call"].status is ToolStatus.UNKNOWN
    assert RUNS == {"notify": 1, "rename": 1}


async def test_a_confirmed_cancellation_and_a_stored_success_are_kept():
    store, reviewing = CrashingStore(), asyncio.Event()
    reviews: list[str] = []

    class Review(Plugin):
        @hook(ReviewToolResult)
        async def review(self, event: ReviewToolResult, next_: Next[ToolResult]) -> ToolResult:
            reviews.append(event.call.name)
            if event.call.name == "rename" and reviews.count("rename") == 1:
                reviewing.set()
                await asyncio.Event().wait()
            return await next_()

    model = ScriptedModel([_calls("upload", "rename"), "finished"])
    plugins = [_crm(Hang(), idempotent=False), Review()]
    await _crash(store, Agent(model=model, plugins=plugins), reviewing)
    async with Agent(model=model, plugins=plugins).session(id="s", store=store) as session:
        await finish(session)
        results = _results(session)
    assert (results["upload-call"].text, results["upload-call"].status) == (
        "upload cancelled",
        ToolStatus.CANCELLED,
    )
    assert results["rename-call"].status is ToolStatus.OK
    assert RUNS == {"upload": 1, "rename": 1}


@pytest.mark.parametrize("receipt", ["none", "cancelled", "success"])
async def test_closing_an_interrupted_turn_keeps_what_is_known(receipt):
    store = CrashingStore()
    hang = Hang("rename" if receipt == "none" else None)
    stop = asyncio.Event()

    class Review(Plugin):
        @hook(ReviewToolResult)
        async def review(self, event: ReviewToolResult, next_: Next[ToolResult]) -> ToolResult:
            stop.set()
            await asyncio.Event().wait()
            return await next_()

    name = "upload" if receipt == "cancelled" else "rename"
    model = ScriptedModel([_calls(name), "finished"])
    plugins = [_crm(hang, idempotent=False)] + ([] if receipt == "none" else [Review()])
    await _crash(
        store, Agent(model=model, plugins=plugins), hang.reached if receipt == "none" else stop
    )
    async with Agent(model=model).session(id="s", store=store) as session:
        await session.abort()
        (result,) = _results(session).values()
    expected = {
        "none": ToolStatus.UNKNOWN,
        "cancelled": ToolStatus.CANCELLED,
        "success": ToolStatus.ERROR,
    }
    assert result.status is expected[receipt]
    assert RUNS[name] == 1


@pytest.mark.parametrize(
    ("before", "after", "runs"),
    [
        pytest.param(True, True, 2, id="idempotent"),
        pytest.param(False, True, 1, id="replaced-by-idempotent"),
        pytest.param(True, False, 1, id="replaced-by-unsafe"),
    ],
)
async def test_only_a_call_that_was_and_still_is_idempotent_runs_again(before, after, runs):
    store, first = CrashingStore(), Hang("rename")
    model = ScriptedModel([_calls("rename"), "finished"])
    await _crash(store, Agent(model=model, plugins=[_crm(first, idempotent=before)]), first.reached)
    reopened = Agent(model=model, plugins=[_crm(Hang(), idempotent=after)])
    async with reopened.session(id="s", store=store) as session:
        await finish(session)
        (result,) = _results(session).values()
    assert RUNS["rename"] == runs
    if runs == 2:
        assert (result.text, result.status) == ("renamed to Ada", ToolStatus.OK)
    else:
        assert result.status is ToolStatus.UNKNOWN


@pytest.mark.parametrize("answer", [Decision.ALLOW, Decision.DENY])
async def test_a_retried_call_asks_for_approval_again(answer):
    store, first = CrashingStore(), Hang("rename")
    asked: list[dict] = []

    def approver(decision: Decision):
        async def ask(request: ApprovalRequestedEvent) -> ApprovalResponse:
            asked.append(dict(request.call.arguments))
            return ApprovalResponse(decision)

        return ask

    model = ScriptedModel([_calls("rename"), "finished"])
    approvals = Approvals(policy=_ask_for_rename, approver=approver(Decision.ALLOW))
    opened = Agent(model=model, approvals=approvals, plugins=[_crm(first, idempotent=True)])
    await _crash(store, opened, first.reached)
    approvals = Approvals(policy=_ask_for_rename, approver=approver(answer))
    reopened = Agent(model=model, approvals=approvals, plugins=[_crm(Hang(), idempotent=True)])
    async with reopened.session(id="s", store=store) as session:
        await finish(session)
        (result,) = _results(session).values()
    assert asked == [{"name": "Ada"}, {"name": "Ada"}]
    assert result.tool_call_id == "rename-call"
    if answer is Decision.ALLOW:
        assert RUNS["rename"] == 2 and result.status is ToolStatus.OK
    else:
        assert RUNS["rename"] == 1 and result.status is ToolStatus.DENIED


async def test_idempotence_is_part_of_the_tool_inspection():
    class Remote(Plugin):
        @tool(idempotent=True)
        async def put(self) -> str:
            return "stored"

    async def handler(arguments, context) -> ToolResult:
        return ToolResult("remote")

    async with Agent(model=ScriptedModel([]), plugins=[Remote()]).session() as session:
        registry = session.scope[ToolRegistry]
        registry.register_external(
            ToolDefinition("upsert", "", {"type": "object"}),
            handler,
            owner=session.scope,
            spec=ToolSpec(idempotent=True),
        )
        put = session.tools.resolve(Remote.put)
        assert put is not None and put.idempotent and not put.readonly
        upsert = registry.plan(ToolCall("upsert")).tool
        assert upsert is not None and upsert.idempotent and not upsert.readonly
        assert registry.retries_safely("put") and registry.retries_safely("upsert")
