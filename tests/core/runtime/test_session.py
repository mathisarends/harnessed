import asyncio

import pytest

from harnessed import Agent as Application
from harnessed import (
    ApprovalRules,
    Approvals,
    Inject,
    Limits,
    Plugin,
    PluginScope,
    Service,
    Session,
    ToolContext,
    hook,
    needs,
    tool,
)
from harnessed.approvals import Approver, CallbackApprover
from harnessed.events import (
    AssistantMessageEvent,
    ModelRequestedEvent,
    TextDeltaEvent,
    ToolCallFinishedEvent,
    ToolProgressEvent,
    TurnEndedEvent,
    TurnOutcome,
    TurnStartedEvent,
)
from harnessed.hooks import PreStep, StepDecision
from harnessed.models import (
    ApprovalResponse,
    Decision,
    ModelChunk,
    ModelInfo,
    Role,
    StopReason,
    ToolCall,
    ToolStatus,
)
from harnessed.sessions import SessionContext
from harnessed.testing import CallbackModel, ScriptedModel
from harnessed.tools import ToolRegistry
from harnessed.tools.hooks import ExecuteTool, ReviewToolResult, ToolPolicy
from tests._audit import Audit
from tests._skills import own_tools


async def test_streaming_tool_loop_and_exact_recorded_requests():

    class FeaturesPlugin(Plugin):
        @tool
        async def add(self, a: int, b: int, call: Inject[ToolContext]) -> int:
            await call.progress("adding")
            return a + b

    features = FeaturesPlugin(name="math")

    model = ScriptedModel(
        [
            [ModelChunk(tool_call=ToolCall("add", {"a": 1, "b": 2}))],
            [ModelChunk(text="The result "), ModelChunk(text="is 3.")],
        ],
        info=ModelInfo("test-model", context_window=128_000),
    )
    harness = Application(
        model=model, approvals=Approvals(default=Decision.ALLOW), plugins=[features]
    )
    async with harness.session() as agent:
        agent_audit = Audit(agent)
        async with agent.stream("Add 1 and 2") as run_stream:
            events = [event async for event in run_stream]
        assert (
            "".join(e.text for e in events if isinstance(e, TextDeltaEvent)) == "The result is 3."
        )
        assert [e.text for e in events if isinstance(e, ToolProgressEvent)] == ["adding"]
        assert any(isinstance(e, ToolCallFinishedEvent) and e.result.content == "3" for e in events)
        recorded = [e.request for e in agent_audit.events if isinstance(e, ModelRequestedEvent)]
        assert recorded == model.requests
        assert agent.last(ModelRequestedEvent).model == model.info
        assert [m.role for m in model.requests[1].messages] == ["user", "assistant", "tool"]
        assert agent.status == "idle"
    assert agent.status == "closed"


class PausingModel(CallbackModel):
    def __init__(self):
        super().__init__(self._chunks)
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def _chunks(self, request):
        if len(self.requests) == 1:
            self.started.set()
            await self.release.wait()
        yield ModelChunk(text=f"response {len(self.requests)}")


async def test_steering_enters_next_step_while_another_run_gets_its_own_turn():
    model = PausingModel()
    async with Application(
        model=model, approvals=Approvals(default=Decision.ALLOW)
    ).session() as agent:
        agent_audit = Audit(agent)
        await agent.submit("first")
        await model.started.wait()
        await agent.steer("steering")
        await agent.submit("second")
        model.release.set()
        await agent.control.join()
        users = [[m.content for m in r.messages if m.role == Role.USER] for r in model.requests]
        assert users == [["first"], ["first", "steering"], ["first", "steering", "second"]]
        assert sum(isinstance(e, TurnStartedEvent) for e in agent_audit.events) == 2
        assert not agent.inbox.pending


async def test_denied_policy_never_enters_execution_or_review_regardless_of_order():
    stages = []

    class FeaturesPlugin(Plugin):
        @hook(ReviewToolResult)
        async def review(self, event, next_):
            stages.append("review")
            return await next_()

        @hook(ExecuteTool)
        async def execute(self, event, next_):
            stages.append("execute")
            return await next_()

        @tool
        async def remove(self) -> str:
            stages.append("tool")
            return "removed"

    features = FeaturesPlugin(name="policies")

    model = ScriptedModel([[ModelChunk(tool_call=ToolCall("remove"))], "Denied."])
    harness = Application(
        model=model,
        approvals=Approvals(
            default=Decision.ALLOW,
            rules=ApprovalRules(ask={features.remove}),
            approver=lambda call: False,
        ),
        plugins=[features],
    )
    async with harness.session() as agent:
        result = await agent.run("remove")
        outcomes = [e.result for e in result.events if isinstance(e, ToolCallFinishedEvent)]
        assert outcomes[0].status == ToolStatus.DENIED
        assert stages == []


async def test_approval_always_is_session_local_and_review_can_steer_nudges():
    asked, stages = ([], [])

    class FeaturesPlugin(Plugin):
        @tool
        async def work(self) -> str:
            stages.append("tool")
            return "done"

        @hook(ToolPolicy)
        async def policy(self, event, next_):
            stages.append("policy")
            return await next_()

        @hook(ReviewToolResult)
        async def review(self, event, next_):
            stages.append("review")
            await event.session.inbox.steer("consider this")
            return (await next_()).with_note("Reviewed")

    features = FeaturesPlugin(name="reviews")

    def approve(request):
        asked.append(request.call.name)
        return ApprovalResponse(Decision.ALLOW, remember=True)

    model = ScriptedModel(
        [[ModelChunk(tool_call=ToolCall("work")), ModelChunk(tool_call=ToolCall("work"))], "Final."]
    )
    harness = Application(
        model=model,
        approvals=Approvals(default=Decision.ALLOW, rules=ApprovalRules(ask={features.work})),
        plugins=[features, Service(Approver, CallbackApprover(approve))],
    )
    async with harness.session() as agent:
        agent_audit = Audit(agent)
        await agent.run("work twice")
        assert asked == ["work"]
        assert stages == ["policy", "tool", "review", "policy", "tool", "review"]
        assert any(m.content == "consider this" for m in model.requests[-1].messages)
        results = [e.result for e in agent_audit.events if isinstance(e, ToolCallFinishedEvent)]
        assert all(result.content == "done\n\nReviewed" for result in results)


async def test_class_plugin_state_is_fresh_for_every_session_and_methods_support_di():

    class Counter(Plugin, needs=(SessionContext,)):
        def __init__(self):
            super().__init__()
            self.count = 0

        @tool
        async def count_calls(self, agent: Inject[SessionContext]) -> int:
            self.count += 1
            assert agent.status == "running"
            return self.count

        @hook(ReviewToolResult)
        async def review(self, event, next_, agent: Inject[SessionContext]):
            assert isinstance(agent.id, str) and agent.id
            return await next_()

    template = Counter()
    model = ScriptedModel(
        [
            [ModelChunk(tool_call=ToolCall("count_calls"))],
            "one",
            [ModelChunk(tool_call=ToolCall("count_calls"))],
            "two",
        ]
    )
    harness = Application(
        model=model, approvals=Approvals(default=Decision.ALLOW), plugins=[template]
    )
    for _ in range(2):
        async with harness.session() as agent:
            result = await agent.run("count")
            assert (
                next(
                    e.result.content for e in result.events if isinstance(e, ToolCallFinishedEvent)
                )
                == "1"
            )
    assert template.count == 0


async def test_function_plugin_can_inject_session_context_with_explicit_needs():
    observed = []

    class Observer(Plugin, needs=(SessionContext, ToolRegistry)):
        agent = needs(SessionContext)
        registry = needs(ToolRegistry)

        async def setup(self, scope: PluginScope) -> None:
            observed.append((self.agent.id, self.registry))

        async def teardown(self, scope: PluginScope) -> None:
            assert self.agent.status == "closed"

    harness = Application(
        model=ScriptedModel(["done"]),
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[Observer()],
    )
    async with harness.session() as agent:
        assert observed == [(agent.id, agent.scope[ToolRegistry])]
        await agent.run("go")


async def test_explicit_and_live_registration():
    class Echo(Plugin):
        @tool
        async def echo(self, text: str) -> str:
            return text

        @hook(ReviewToolResult)
        async def review(self, event, next_):
            return (await next_()).with_note("ok")

    class Alias(Plugin):
        @tool
        async def alias(self, text: str) -> str:
            return text

    class Live(Plugin):
        @tool
        async def live(self, text: str) -> str:
            return text

    model = ScriptedModel([[ModelChunk(tool_call=ToolCall("echo", {"text": "hello"}))], "done"])
    harness = Application(
        model=model, approvals=Approvals(default=Decision.ALLOW), plugins=[Echo(), Alias()]
    )
    async with harness.session() as agent:
        handle = await agent.mount(Live())
        seen = []
        agent.scope.on(ToolCallFinishedEvent, lambda event: seen.append(event.result.content))
        await agent.run("echo")
        assert seen == ["hello\n\nok"]
        assert {d.name for d in own_tools(model.requests[0].tools)} == {"echo", "alias", "live"}
        await handle.aclose()
        assert {d.name for d in own_tools(agent.scope[ToolRegistry].definitions)} == {
            "echo",
            "alias",
        }


async def test_pre_step_rejection_consumes_input_permanently():
    model = ScriptedModel(["second"])
    harness = Application(model=model, approvals=Approvals(default=Decision.ALLOW))
    async with harness.session() as agent:
        agent_audit = Audit(agent)
        reject = True

        @agent.scope.on(PreStep)
        async def gate(event, next_):
            return StepDecision.reject() if reject else await next_()

        result = await agent.run("first")
        assert result.stop_reason == StopReason.REJECTED
        assert not model.requests and not agent.inbox.pending
        reject = False
        await agent.submit("second")
        await agent.control.join()
        assert len(model.requests) == 1 and not agent.inbox.pending
        assert all(message.text != "first" for message in model.requests[0].messages)
        assert len(agent_audit.turns) == 2


async def test_cancel_before_driver_starts_and_reuse_agent():
    model = ScriptedModel(["after cancel"])
    async with Application(
        model=model, approvals=Approvals(default=Decision.ALLOW)
    ).session() as agent:
        await agent.submit("discard")
        await agent.abort()
        assert agent.status == "idle" and (not agent.inbox.pending)
        assert (await agent.run("new")).text == "after cancel"


async def test_cancel_stream_preserves_visible_prefix_and_closes_turn():
    started = asyncio.Event()

    class PartialModel(CallbackModel):
        def __init__(self):
            super().__init__(self._chunks)

        async def _chunks(self, request):
            yield ModelChunk(text="visible prefix")
            started.set()
            await asyncio.Event().wait()

    async with Application(
        model=PartialModel(), approvals=Approvals(default=Decision.ALLOW)
    ).session() as agent:
        agent_audit = Audit(agent)
        await agent.submit("go")
        await asyncio.wait_for(started.wait(), timeout=5)
        await agent.abort()
        partial = next(e for e in agent_audit.events if isinstance(e, AssistantMessageEvent))
        assert partial.interrupted and partial.message.content == "visible prefix"
        assert isinstance(agent.log.last(TurnEndedEvent), TurnEndedEvent)
        assert agent.log.last(TurnEndedEvent).reason == TurnOutcome.ABORTED


async def test_cancel_tool_answers_outstanding_call_and_sets_signal():
    started = asyncio.Event()
    calls = []

    class BundlePlugin(Plugin):
        @tool
        async def wait(self, call: Inject[ToolContext]) -> str:
            calls.append(call)
            started.set()
            await asyncio.Event().wait()
            return "never"

    bundle = BundlePlugin(name="blocking")

    model = ScriptedModel([[ModelChunk(tool_call=ToolCall("wait"))]])
    async with Application(
        model=model, approvals=Approvals(default=Decision.ALLOW), plugins=[bundle]
    ).session() as agent:
        agent_audit = Audit(agent)
        await agent.submit("go")
        await asyncio.wait_for(started.wait(), timeout=5)
        await agent.abort()
        assert calls[0].signal.is_set()
        results = [e.result for e in agent_audit.events if isinstance(e, ToolCallFinishedEvent)]
        assert len(results) == 1 and results[0].is_error


async def test_same_harness_rejects_two_live_writers_and_max_steps_bounds_the_loop():

    class BundlePlugin(Plugin):
        @tool
        async def again(self) -> str:
            return "again"

    bundle = BundlePlugin(name="loop")

    model = ScriptedModel([[ModelChunk(tool_call=ToolCall("again"))]] * 2)
    harness = Application(
        model=model,
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[bundle, Limits(max_steps=2)],
    )
    async with harness.session() as agent:
        agent_audit = Audit(agent)
        async with harness.session() as independent:
            assert independent.id != agent.id and not independent.messages
        await agent.run("loop")
        assert agent_audit.events[-1].reason == TurnOutcome.MAX_STEPS


async def test_observer_failure_closes_model_iterator_before_run_returns():
    closed = asyncio.Event()

    class ResourceModel(CallbackModel):
        def __init__(self):
            super().__init__(self._chunks)

        async def _chunks(self, request):
            try:
                yield ModelChunk(text="partial")
                await asyncio.Event().wait()
            finally:
                closed.set()

    async with Application(
        model=ResourceModel(), approvals=Approvals(default=Decision.ALLOW)
    ).session() as agent:

        @agent.scope.on(TextDeltaEvent)
        def broken(event):
            raise ValueError("observer failure")

        with pytest.raises(ValueError, match="observer failure"):
            await agent.run("go")
        assert closed.is_set()
        assert agent.log.messages[-1].content == "partial"


async def test_policy_ask_routes_to_approver_seam():
    asked = []

    class FeaturesPlugin(Plugin):
        @hook(ToolPolicy)
        async def policy(self, event, next_):
            return Decision.ASK

        @tool
        async def approved(self) -> str:
            return "allowed"

    features = FeaturesPlugin(name="ask")

    def approve(request):
        asked.append(request.call.name)
        return Decision.ALLOW

    model = ScriptedModel([[ModelChunk(tool_call=ToolCall("approved"))], "done"])
    harness = Application(
        model=model,
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[features, Service(Approver, CallbackApprover(approve))],
    )
    async with harness.session() as agent:
        await agent.run("ask")
        assert asked == ["approved"]


async def test_canceling_when_idle_waiter_does_not_cancel_the_agent():
    model = PausingModel()
    async with Application(
        model=model, approvals=Approvals(default=Decision.ALLOW)
    ).session() as agent:
        await agent.submit("go")
        await model.started.wait()
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(agent.control.join(), timeout=0.01)
        assert agent.status == "running"
        model.release.set()
        await agent.control.join()
        assert agent.log.messages[-1].content == "response 1"


async def test_plugins_resolve_the_session_context_but_never_the_application_session():
    async with Application(model=ScriptedModel([])).session() as session:
        assert Session not in session.scope
        assert session.scope[SessionContext].log is session.log
