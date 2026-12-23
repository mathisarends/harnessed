import asyncio
from collections import Counter

import pytest

from harnessed import (
    Agent,
    ApprovalRules,
    Approvals,
    Decision,
    Inject,
    Plugin,
    ReActLoop,
    ToolContext,
    hook,
    tool,
)
from harnessed.errors import SessionStateError
from harnessed.events import (
    ToolCallFinishedEvent,
    ToolCallRequestedEvent,
    ToolExecutionFinishedEvent,
    ToolExecutionStartedEvent,
)
from harnessed.hooks import ExecuteTool, Next, ReviewToolResult, ToolPolicy
from harnessed.models import ModelChunk, ToolCall, ToolKind, ToolMessage, ToolStatus
from harnessed.testing import CallbackModel, ScriptedModel
from harnessed.tools import ToolChain, ToolContexts, ToolSpec
from harnessed.tools.decorator import declare_tool
from tests._audit import Audit
from tests._crashes import WAIT_SECONDS, CrashingStore, ProcessDied, finish


class Orders(Plugin, provides=True):
    def __init__(self, *, delay_seconds: float = 0.0, hang_on: int | None = None) -> None:
        super().__init__()
        self.delay_seconds = delay_seconds
        self.hang_on = hang_on
        self.active: set[str] = set()
        self.overlaps: Counter[str] = Counter()
        self.reached = asyncio.Event()
        self.refunded: list[int] = []
        self.read = 0

    @tool(readonly=True, parallel=True)
    async def look_up(self, order_id: int) -> str:
        self.recipe.read += 1
        await self._work(f"look_up:{order_id}")
        if order_id == self.recipe.hang_on:
            self.recipe.reached.set()
            await asyncio.Event().wait()
        return f"order {order_id}"

    @tool(parallel=True, resources=lambda call: [str(call.arguments["order_id"])])
    async def annotate(self, order_id: int, note: str) -> str:
        await self._work(f"annotate:{order_id}")
        return note

    @tool
    async def refund(self, order_id: int) -> str:
        if order_id == self.recipe.hang_on:
            self.recipe.reached.set()
            await asyncio.Event().wait()
        await self._work("refund")
        self.recipe.refunded.append(order_id)
        return f"refunded {order_id}"

    @tool(chain=ToolChain.STOP_AFTER)
    async def finish(self) -> str:
        return "finished"

    async def _work(self, name: str) -> None:
        state = self.recipe
        for other in state.active:
            state.overlaps[" | ".join(sorted((name, other)))] += 1
        state.active.add(name)
        try:
            await asyncio.sleep(state.delay_seconds)
        finally:
            state.active.discard(name)


def _dispatcher(script, *, timeout_seconds: float | None = None) -> Plugin:
    class Dispatcher(Plugin):
        @declare_tool(ToolSpec(kind=ToolKind.DISPATCH, timeout_seconds=timeout_seconds))
        async def dispatch(self, *, context: Inject[ToolContext]) -> str:
            return str(await script(context))

    return Dispatcher()


def _agent(
    orders: Orders,
    script,
    *,
    calls: tuple[str, ...] = ("dispatch",),
    timeout_seconds: float | None = None,
    extra: tuple[Plugin, ...] = (),
    **options: object,
) -> Agent:
    steps = [ModelChunk(tool_call=ToolCall(name, {}, id=name)) for name in calls]
    return Agent(
        model=ScriptedModel([steps, "done"] if calls else ["done"]),
        plugins=[orders, _dispatcher(script, timeout_seconds=timeout_seconds), *extra],
        **options,
    )


async def _run(agent: Agent):
    async with agent.session() as session:
        audit = Audit(session)
        async with asyncio.timeout(WAIT_SECONDS):
            result = await session.run("go")
        return result, audit.events, session.messages


async def test_a_nested_call_returns_to_its_caller_and_not_to_the_model():
    async def script(context: ToolContext) -> str:
        first = await context.call_tool("look_up", {"order_id": 1})
        second = await context.call_tool("refund", {"order_id": 2})
        return f"{first.text}, {second.text}"

    result, events, messages = await _run(_agent(Orders(), script))

    ((call, outcome),) = result.tool_calls
    assert (call.name, outcome.text) == ("dispatch", "order 1, refunded 2")
    assert [m.tool_call_id for m in messages if isinstance(m, ToolMessage)] == ["dispatch"]
    requested = {e.call.id: e.parent_call_id for e in events if type(e) is ToolCallRequestedEvent}
    finished = {e.call_id: e.parent_call_id for e in events if type(e) is ToolCallFinishedEvent}
    first, second = [key for key, parent in requested.items() if parent == "dispatch"]
    assert requested == {"dispatch": None, first: "dispatch", second: "dispatch"}
    assert finished == requested
    started = [e.call_id for e in events if isinstance(e, ToolExecutionStartedEvent)]
    receipts = [e.call_id for e in events if isinstance(e, ToolExecutionFinishedEvent)]
    assert started == ["dispatch", first, second]
    assert receipts == [first, second, "dispatch"]


async def test_nested_calls_pass_the_same_hooks_as_direct_calls():
    seen: list[str] = []

    class Hooks(Plugin):
        @hook(ToolPolicy)
        async def policy(self, event: ToolPolicy, next: Next):
            seen.append(f"policy {event.call.name}")
            return await next()

        @hook(ExecuteTool)
        async def execute(self, event: ExecuteTool, next: Next):
            seen.append(f"execute {event.call.name}")
            return await next()

        @hook(ReviewToolResult)
        async def review(self, event: ReviewToolResult, next: Next):
            result = await next()
            return result.with_text(result.text.replace("order", "[redacted]"))

    async def script(context: ToolContext) -> str:
        result = await context.call_tool("look_up", {"order_id": 1})
        return result.text

    result, _, _ = await _run(_agent(Orders(), script, extra=(Hooks(),)))

    assert result.tool_calls[0][1].text == "[redacted] 1"
    assert seen == ["policy dispatch", "execute dispatch", "policy look_up", "execute look_up"]


async def test_nested_calls_run_beside_a_caller_that_holds_the_only_slot():
    async def script(context: ToolContext) -> int:
        calls = (context.call_tool("look_up", {"order_id": number}) for number in range(5))
        results = await asyncio.gather(*calls)
        return sum(not result.is_error for result in results)

    orders = Orders(delay_seconds=0.005)
    result, _, _ = await _run(_agent(orders, script, loop=ReActLoop(max_parallel_tools=1)))

    assert result.tool_calls[0][1].text == "5"
    assert not orders.overlaps


async def test_nested_calls_keep_the_scheduling_rules_of_a_response():
    async def script(context: ToolContext) -> str:
        await asyncio.gather(
            context.call_tool("look_up", {"order_id": 1}),
            context.call_tool("look_up", {"order_id": 2}),
            context.call_tool("annotate", {"order_id": 3, "note": "a"}),
            context.call_tool("annotate", {"order_id": 3, "note": "b"}),
            context.call_tool("refund", {"order_id": 4}),
            context.call_tool("look_up", {"order_id": 5}),
        )
        return "ok"

    orders = Orders(delay_seconds=0.02)
    result, _, _ = await _run(_agent(orders, script))

    assert result.tool_calls[0][1].text == "ok"
    assert orders.overlaps["look_up:1 | look_up:2"]
    assert orders.overlaps["annotate:3 | look_up:1"]
    assert not orders.overlaps["annotate:3 | annotate:3"]
    assert not [pair for pair in orders.overlaps if "refund" in pair]


async def test_the_callers_clock_stops_while_nested_calls_run_or_wait_for_approval():
    async def approve(request) -> Decision:
        await asyncio.sleep(0.15)
        return Decision.ALLOW

    async def script(context: ToolContext) -> str:
        first = await context.call_tool("refund", {"order_id": 1})
        others = await asyncio.gather(
            *(context.call_tool("look_up", {"order_id": number}) for number in range(3))
        )
        return " ".join(result.status for result in (first, *others))

    orders = Orders(delay_seconds=0.08)
    approvals = Approvals(default=Decision.ASK, approver=approve)
    agent = _agent(orders, script, approvals=approvals, timeout_seconds=0.1)
    result, _, _ = await _run(agent)

    assert result.tool_calls[0][1].text == "ok ok ok ok"


async def test_the_callers_clock_continues_after_overlapping_nested_calls():
    async def script(context: ToolContext) -> str:
        await asyncio.gather(
            context.call_tool("look_up", {"order_id": 1}),
            context.call_tool("annotate", {"order_id": 2, "note": "a"}),
        )
        await asyncio.sleep(WAIT_SECONDS)
        return "too late"

    agent = _agent(Orders(delay_seconds=0.08), script, timeout_seconds=0.05)
    result, _, _ = await _run(agent)

    assert result.tool_calls[0][1].status is ToolStatus.TIMEOUT


async def test_a_default_decision_applies_to_the_nested_calls_and_not_to_their_dispatcher():
    asked: list[str] = []

    def approve(request) -> Decision:
        asked.append(request.call.name)
        return Decision.DENY

    async def script(context: ToolContext) -> str:
        result = await context.call_tool("refund", {"order_id": 1})
        return f"{result.status}: {result.text}"

    orders = Orders()
    approvals = Approvals(default=Decision.ASK, approver=approve)
    result, _, _ = await _run(_agent(orders, script, approvals=approvals))

    assert result.tool_calls[0][1].text == "denied: User declined this action"
    assert asked == ["refund"]
    assert orders.refunded == []


async def test_unfinished_nested_calls_end_with_their_caller():
    contexts: list[ToolContext] = []

    async def script(context: ToolContext) -> str:
        contexts.append(context)
        task = asyncio.create_task(context.call_tool("refund", {"order_id": 7}))
        await orders.reached.wait()
        assert not task.done()
        return "left early"

    orders = Orders(hang_on=7)
    result, events, _ = await _run(_agent(orders, script))

    assert result.tool_calls[0][1].text == "left early"
    finished = [e for e in events if isinstance(e, ToolCallFinishedEvent)]
    assert [(e.call.name, e.result.status) for e in finished] == [
        ("refund", ToolStatus.CANCELLED),
        ("dispatch", ToolStatus.OK),
    ]
    with pytest.raises(SessionStateError, match="finished tool"):
        await contexts[0].call_tool("refund", {"order_id": 8})


async def test_a_failed_caller_reports_the_effects_it_already_had():
    async def script(context: ToolContext) -> str:
        await context.call_tool("look_up", {"order_id": 1})
        await context.call_tool("refund", {"order_id": 1})
        await context.call_tool("refund", {"order_id": "two"})
        raise RuntimeError("bug")

    result, _, _ = await _run(_agent(Orders(), script))

    ((_, outcome),) = result.tool_calls
    assert outcome.status is ToolStatus.ERROR
    assert outcome.text == (
        "dispatch failed: RuntimeError\n\n"
        "It had already made these tool calls:\n"
        "- refund(order_id=1): ok\n"
        '- refund(order_id="two"): error\n'
        "Check the current state before repeating any of them."
    )


async def test_a_nested_call_that_ends_the_action_chain_ends_it_for_the_response_too():
    async def script(context: ToolContext) -> str:
        await context.call_tool("finish")
        later = await context.call_tool("refund", {"order_id": 1})
        return later.status

    orders = Orders()
    agent = _agent(orders, script, calls=("dispatch", "refund"))
    result, _, _ = await _run(agent)

    assert [outcome.text for _, outcome in result.tool_calls] == [
        "skipped",
        "Skipped because an earlier tool ended this action chain",
    ]
    assert orders.refunded == []


async def test_cancelling_the_turn_stops_the_nested_calls():
    async def script(context: ToolContext) -> str:
        await context.call_tool("refund", {"order_id": 1})
        await context.call_tool("refund", {"order_id": 7})
        return "unreachable"

    orders = Orders(hang_on=7)
    async with _agent(orders, script).session() as session:
        audit = Audit(session)
        await session.submit("go")
        await asyncio.wait_for(orders.reached.wait(), WAIT_SECONDS)
        await session.abort()
        await asyncio.wait_for(session.wait_until_idle(), WAIT_SECONDS)
        (message,) = [m for m in session.messages if isinstance(m, ToolMessage)]

    assert message.status is ToolStatus.CANCELLED
    assert "- refund(order_id=1): ok\n- refund(order_id=7): cancelled" in message.text
    requested = {e.call.id for e in audit.events if isinstance(e, ToolCallRequestedEvent)}
    finished = {e.call_id for e in audit.events if isinstance(e, ToolCallFinishedEvent)}
    assert requested == finished
    assert "dispatch" in requested and len(requested) == 3


async def _crash(store: CrashingStore, agent: Agent, reached: asyncio.Event) -> None:
    async with agent.session(id="s", store=store) as session:
        await session.submit("go")
        await asyncio.wait_for(reached.wait(), WAIT_SECONDS)
        store.die()
    store.restart()


async def _reopen(store: CrashingStore, agent: Agent) -> ToolMessage:
    async with agent.session(id="s", store=store) as session:
        await finish(session)
        (message,) = [m for m in session.messages if isinstance(m, ToolMessage)]
    return message


async def test_a_crash_after_a_nested_effect_reports_it_instead_of_running_again():
    async def script(context: ToolContext) -> str:
        await context.call_tool("refund", {"order_id": 1})
        await context.call_tool("refund", {"order_id": 2})
        return "refunded"

    store, crashing = CrashingStore(), Orders(hang_on=2)
    await _crash(store, _agent(crashing, script), crashing.reached)
    reopened = Orders()
    message = await _reopen(store, _agent(reopened, script, calls=()))

    assert crashing.refunded == [1]
    assert reopened.refunded == []
    assert message.status is ToolStatus.UNKNOWN
    assert "- refund(order_id=1): ok\n- refund(order_id=2): unknown" in message.text


async def test_a_crash_during_nested_reads_runs_the_dispatcher_again():
    async def script(context: ToolContext) -> str:
        first = await context.call_tool("look_up", {"order_id": 1})
        second = await context.call_tool("look_up", {"order_id": 2})
        return f"{first.text}, {second.text}"

    store, crashing = CrashingStore(), Orders(hang_on=2)
    await _crash(store, _agent(crashing, script), crashing.reached)
    reopened = Orders()
    message = await _reopen(store, _agent(reopened, script, calls=()))

    assert message.status is ToolStatus.OK
    assert message.text == "order 1, order 2"
    assert reopened.read == 2


async def test_a_crash_during_a_nested_approval_asks_again_and_runs_once():
    async def script(context: ToolContext) -> str:
        await context.call_tool("look_up", {"order_id": 1})
        result = await context.call_tool("refund", {"order_id": 1})
        return result.text

    waiting = asyncio.Event()
    asked: list[str] = []

    async def wait_forever(_request) -> Decision:
        waiting.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    def allow(request) -> Decision:
        asked.append(request.call.name)
        return Decision.ALLOW

    store, crashing, reopened = CrashingStore(), Orders(), Orders()
    rules = ApprovalRules(ask=[Orders.refund])
    asking = Approvals(rules=rules, approver=wait_forever)
    await _crash(store, _agent(crashing, script, approvals=asking), waiting)
    answering = Approvals(rules=rules, approver=allow)
    message = await _reopen(store, _agent(reopened, script, calls=(), approvals=answering))

    assert crashing.refunded == []
    assert message.text == "refunded 1"
    assert asked == ["refund"]
    assert reopened.refunded == [1]
    assert not store.checkpoint("s").pending_approvals


async def _survive(writes: int) -> bool:
    async def script(context: ToolContext) -> str:
        await context.call_tool("look_up", {"order_id": 1})
        await context.call_tool("refund", {"order_id": 1})
        await context.call_tool("refund", {"order_id": 2})
        return "refunded"

    async def respond(request):
        if any(isinstance(message, ToolMessage) for message in request.messages):
            yield ModelChunk(text="done")
        else:
            yield ModelChunk(tool_call=ToolCall("dispatch", {}, id="dispatch"))

    def agent(orders: Orders) -> Agent:
        return Agent(model=CallbackModel(respond), plugins=[orders, _dispatcher(script)])

    store, crashing, reopened = CrashingStore(writes=writes), Orders(), Orders()
    crashed = False
    async with agent(crashing).session(id="s", store=store) as session:
        try:
            await session.run("go")
        except ProcessDied:
            crashed = True
    store.restart()
    message = await _reopen(store, agent(reopened))
    assert sorted(crashing.refunded + reopened.refunded) in ([], [1], [1, 2]), writes
    if message.status is not ToolStatus.OK:
        assert all(f"refund(order_id={n})" in message.text for n in crashing.refunded), writes
        assert reopened.refunded == [], writes
    return crashed


async def test_a_crash_after_any_commit_repeats_no_nested_effect():
    writes = 1
    while await _survive(writes):
        writes += 1
    assert writes > 5


async def test_only_a_running_tool_can_call_other_tools():
    async with Agent(model=ScriptedModel([])).session() as session:
        context = session.scope[ToolContexts].create(ToolCall("look_up", {}))
        with pytest.raises(SessionStateError, match="session runs"):
            await context.call_tool("look_up")


@pytest.mark.parametrize(("keys", "expected"), [(("same",), 1), ((), 2)])
async def test_two_parents_share_step_capacity_and_resources(keys, expected):
    work_seconds = 0.05
    active = peak = 0

    class Workers(Plugin):
        @tool(parallel=True)
        async def parent(self, context: Inject[ToolContext]) -> str:
            children = (context.call_tool("work") for _ in range(2))
            results = await asyncio.gather(*children)
            return " ".join(result.text for result in results)

        @tool(parallel=True, resources=keys)
        async def work(self) -> str:
            nonlocal active, peak
            active += 1
            peak = max(active, peak)
            await asyncio.sleep(work_seconds)
            active -= 1
            return "done"

    calls = [ModelChunk(tool_call=ToolCall("parent", id=key)) for key in ("a", "a:1")]
    model = ScriptedModel([calls, "done"])
    agent = Agent(model=model, plugins=[Workers()], loop=ReActLoop(max_parallel_tools=2))
    result, events, _ = await _run(agent)
    assert [r.text for _, r in result.tool_calls] == ["done done", "done done"]
    ids = {e.call.id for e in events if isinstance(e, ToolCallRequestedEvent)}
    assert len(ids) == 6
    assert peak == expected


async def test_nested_receipts_are_bounded_while_the_caller_reads_the_complete_value():
    class Data(Plugin):
        @tool(output_limit=256)
        def large(self) -> str:
            return "x" * 5000

    async def script(context: ToolContext) -> int:
        result = await context.call_tool("large")
        return len(result.text)

    result, events, _ = await _run(_agent(Orders(), script, extra=(Data(),)))
    assert result.tool_calls[0][1].text == "5000"
    copies = [
        e.result
        for e in events
        if isinstance(e, ToolExecutionFinishedEvent | ToolCallFinishedEvent)
        and e.call_id != "dispatch"
    ]
    assert len(copies) == 2
    assert all(len(copy.text) == 256 and copy.truncation is not None for copy in copies)
