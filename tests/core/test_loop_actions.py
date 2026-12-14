from dataclasses import replace
from typing import ClassVar

import pytest

from harnessed import ActiveTurn, Agent, Approvals, Inject, Loop, Plugin, ToolContext, hook, tool
from harnessed.errors import ConfigError
from harnessed.events import Message, Model, Step, Tool
from harnessed.hooks import PrepareRequest, PreStep, ReviewToolResult, StepDecision
from harnessed.models import StopReason, ToolCall, ToolRequirement, ToolStatus, UserMessage
from harnessed.testing import ScriptedModel
from tests._commits import CommitRecorder


class LookupLoop(Loop):
    requires_model: ClassVar[bool] = False

    async def run_turn(self, turn: ActiveTurn) -> None:
        await turn.start()
        result = await turn.call_tool(ToolCall("lookup", {"key": "city"}))
        if result is None:
            return
        assert turn.steps[-1].action.name == "lookup"
        assert turn.steps[-1].request is None
        assert result == turn.steps[-1].action_result
        await turn.end()


class Directory(Plugin):
    def __init__(self, seen: list[str]) -> None:
        super().__init__()
        self.seen = seen

    @hook(PrepareRequest)
    async def prepare(self, _event, next_):
        request = await next_()
        return replace(request, messages=(UserMessage("filtered"),))

    @tool
    def lookup(self, key: str, *, context: Inject[ToolContext]) -> str:
        self.seen.append(context.messages[-1].text)
        return f"private {key}"

    @hook(ReviewToolResult)
    async def review(self, _event, next_):
        result = await next_()
        return replace(result, content="reviewed")


async def test_local_step_commits_a_reviewed_tool_pair_and_no_model_request():
    seen: list[str] = []
    store = CommitRecorder(documents=True)
    agent = Agent(loop=LookupLoop(), plugins=[Directory(seen)])
    async with agent.session(store=store, id="local") as session:
        result = await session.run("original")
        assert session.model_request_count == 0
        assert seen == ["filtered"]
        assert not any(
            isinstance(e, Model.RequestedEvent | Message.AssistantEvent) for e in result.events
        )
        ((call, receipt),) = result.tool_calls
        assert receipt.content == "reviewed"
        assert [e.call for e in result.events if isinstance(e, Step.ActionEvent)] == [call]
        assert [m.text for m in result.messages] == ["original", "", "reviewed"]

    model = ScriptedModel(["ok"])
    async with Agent(model=model).session(store=store, id="local") as reopened:
        await reopened.run("continue")
    messages = model.requests[0].messages
    assert messages[-3].tool_calls == (call,)
    assert messages[-2].tool_call_id == call.id
    assert messages[-2].text == "reviewed"


async def test_direct_call_obeys_approvals():
    seen: list[str] = []
    agent = Agent(
        loop=LookupLoop(), approvals=Approvals(deny=[Directory.lookup]), plugins=[Directory(seen)]
    )
    result = await agent.run("request")
    assert result.tool_calls[0][1].status == ToolStatus.DENIED
    assert not seen


async def test_local_steps_share_the_turn_limit():
    class Twice(Loop):
        requires_model = False

        async def run_turn(self, turn: ActiveTurn) -> None:
            await turn.start()
            for _ in range(2):
                if await turn.call_tool(ToolCall("lookup", {"key": "city"})) is None:
                    return
            await turn.end()

    seen: list[str] = []
    result = await Agent(loop=Twice(), plugins=[Directory(seen)]).run("go", max_steps=1)
    assert result.stop_reason == StopReason.MAX_STEPS
    assert seen == ["filtered"]


async def test_pre_step_can_reject_a_local_call_before_recording_an_action():
    class Reject(Plugin):
        @hook(PreStep)
        def reject(self, _event, _next):
            return StepDecision.reject()

    result = await Agent(loop=LookupLoop(), plugins=[Reject()]).run("ignore")
    assert result.stop_reason == StopReason.REJECTED
    assert not any(isinstance(e, Step.ActionEvent | Tool.CallRequestedEvent) for e in result.events)


async def test_local_actions_require_an_admitted_tool():
    class Disable(Plugin):
        @hook(PrepareRequest)
        async def disable(self, _event, next_):
            request = await next_()
            return replace(request, tool_requirement=ToolRequirement.no_tool())

    seen: list[str] = []
    with pytest.raises(ConfigError, match="excludes"):
        await Agent(loop=LookupLoop(), plugins=[Disable(), Directory(seen)]).run("check")
    assert not seen
