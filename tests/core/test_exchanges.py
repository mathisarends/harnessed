import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace

import pytest

from harnessed import ActiveTurn, Agent, Approvals, Decision, Loop, Plugin, hook, tool
from harnessed.events import Message, Model, Step, Tool, Turn, TurnOutcome
from harnessed.hooks import (
    ExecuteTool,
    PrepareRequest,
    PreStep,
    ReviewToolResult,
    StepDecision,
    ToolPolicy,
)
from harnessed.models import (
    AssistantMessage,
    ModelInfo,
    ModelRequest,
    ModelResponse,
    ModelUsage,
    StopReason,
    ToolCall,
    ToolMessage,
    ToolStatus,
)
from harnessed.testing import ScriptedModel
from tests._commits import CommitRecorder

_SOURCE = ModelInfo("channel", supports_structured_output=True)
_TIMEOUT_SECONDS = 5


class ChannelLoop(Loop):
    requires_model = False

    def __init__(self, respond: Callable[[ModelRequest], Awaitable[ModelResponse]]) -> None:
        super().__init__()
        self.respond = respond

    async def run_turn(self, turn: ActiveTurn) -> None:
        await turn.start()
        while (step := await turn.exchange(_SOURCE, self.respond)) is not None:
            if not any(isinstance(event, Tool.CallRequestedEvent) for event in step.events):
                await turn.end()
                return


class ExchangeTools(Plugin):
    def __init__(self, actions: list[str]) -> None:
        super().__init__()
        self.actions = actions

    @hook(PrepareRequest)
    async def prepare(self, event, next_):
        self.actions.append(f"prepare {event.step}")
        return await next_()

    @hook(ToolPolicy)
    async def policy(self, event, next_):
        self.actions.append(f"policy {event.call.name}")
        return await next_()

    @hook(ExecuteTool)
    async def execute(self, event, next_):
        self.actions.append(f"execute {event.call.name}")
        return await next_()

    @tool
    def lookup(self) -> str:
        self.actions.append("lookup")
        return "raw"

    @hook(ReviewToolResult)
    async def review(self, event, next_):
        self.actions.append(f"review {event.result.content}")
        result = await next_()
        return replace(result, content="reviewed")


async def lookup(request: ModelRequest) -> ModelResponse:
    last = request.messages[-1]
    if isinstance(last, ToolMessage):
        assert last.tool_call_id == "lookup-1"
        return ModelResponse(AssistantMessage(last.text), ModelUsage(4, 2))
    assert "lookup" in {definition.name for definition in request.tools}
    call = ToolCall("lookup", id="lookup-1")
    return ModelResponse(
        AssistantMessage(tool_calls=(call,)), ModelUsage(2, 1), StopReason.TOOL_CALLS
    )


async def test_loop_owns_responses_and_the_engine_owns_tools_history_and_accounting():
    actions: list[str] = []
    agent = Agent(loop=ChannelLoop(lookup), plugins=[ExchangeTools(actions)])
    store = CommitRecorder(documents=True)
    async with agent.session(store=store, id="channel") as session:
        result = await session.run("check")
        assert result.text == "reviewed"
        assert result.usage.total_tokens == 9
        assert session.model_request_count == 2
        requests = [event for event in result.events if isinstance(event, Model.RequestedEvent)]
        assert [event.model for event in requests] == [_SOURCE, _SOURCE]
        assert [
            event.request_id for event in result.events if isinstance(event, Message.AssistantEvent)
        ] == [event.request_id for event in requests]
        assert [event.step for event in result.events if isinstance(event, Step.EndedEvent)] == [
            1,
            2,
        ]

    other = Agent(model=ScriptedModel(["continued"]))
    async with other.session(store=store, id="channel") as session:
        assert [message.text for message in session.messages] == [
            "check",
            "",
            "reviewed",
            "reviewed",
        ]
        followup = await session.run("again")
        assert followup.text == "continued"
    assert actions == [
        "prepare 1",
        "policy lookup",
        "execute lookup",
        "lookup",
        "review raw",
        "prepare 2",
    ]


async def test_exchange_approval_denial_and_step_limit_prevent_execution_and_another_reply():
    actions: list[str] = []
    approvals = Approvals(default=Decision.ASK, approver=lambda _: Decision.DENY)
    agent = Agent(loop=ChannelLoop(lookup), plugins=[ExchangeTools(actions)], approvals=approvals)
    result = await agent.run("check", max_steps=1)
    assert actions == ["prepare 1", "policy lookup"]
    assert result.tool_calls[0][1].status == ToolStatus.DENIED
    assert result.stop_reason == StopReason.MAX_STEPS


async def test_exchange_rejection_precedes_the_callback():
    class Reject(Plugin):
        @hook(PreStep)
        def reject(self, _event, _next):
            return StepDecision.reject()

    async def unexpected(_request):
        pytest.fail("Rejected input reached the transport")

    result = await Agent(loop=ChannelLoop(unexpected), plugins=[Reject()]).run("check")
    assert result.stop_reason == StopReason.REJECTED


async def test_exchange_cancellation_closes_the_request_and_allows_the_next_turn():
    waiting = asyncio.Event()
    release = asyncio.Event()

    async def blocked(request):
        if request.messages[-1].text == "wait":
            waiting.set()
            await release.wait()
        return ModelResponse(AssistantMessage("ok"))

    async with (
        asyncio.timeout(_TIMEOUT_SECONDS),
        Agent(loop=ChannelLoop(blocked)).session() as session,
    ):
        pending = await session.submit("wait")
        await waiting.wait()
        await pending.cancel()
        first = await pending.result()
        assert first.stop_reason == StopReason.ABORTED
        assert sum(isinstance(e, Model.RequestFailedEvent) for e in first.events) == 1
        assert first.events[-1] == Turn.EndedEvent(first.turn_id, TurnOutcome.ABORTED)
        second = await session.run("next")
        assert second.text == "ok"


async def test_exchange_rejects_repeated_call_ids_before_tool_execution():
    actions: list[str] = []

    async def duplicate(_request):
        call = ToolCall("lookup", id="same")
        return ModelResponse(AssistantMessage(tool_calls=(call, call)))

    agent = Agent(loop=ChannelLoop(duplicate), plugins=[ExchangeTools(actions)])
    with pytest.raises(ValueError, match="duplicate tool call ids"):
        await agent.run("check")
    assert actions == ["prepare 1"]


async def test_exchange_can_share_a_turn_with_an_ordinary_model_step():
    class Mixed(Loop):
        async def run_turn(self, turn: ActiveTurn) -> None:
            await turn.start()
            if await turn.exchange(_SOURCE, lookup) is not None and await turn.step() is not None:
                await turn.end()

    model = ScriptedModel(["ok"])
    result = await Agent(model=model, loop=Mixed(), plugins=[ExchangeTools([])]).run("go")
    assert result.text == "ok"
    assert model.requests[0].messages[-1].text == "reviewed"
