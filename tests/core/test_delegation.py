import json
from dataclasses import replace

import pytest

from harnessed import (
    ActiveTurn,
    Agent,
    Approvals,
    Delegation,
    Inject,
    Loop,
    Plugin,
    PluginScope,
    ToolContext,
    hook,
    tool,
)
from harnessed.errors import ConfigError
from harnessed.hooks import PrepareDelegation, PrepareRequest, ResolveDelegation, ReviewToolResult
from harnessed.models import ToolCall, ToolResult, ToolStatus, UserMessage
from harnessed.plugins import Subagents
from harnessed.sessions import SessionContext
from harnessed.testing import ScriptedModel, call


class DispatchLoop(Loop):
    requires_model = False

    async def run_turn(self, turn: ActiveTurn) -> None:
        await turn.start()
        if not turn.steps:
            result = await turn.delegate("editor", "Summarize", fork=True)
            if result is None:
                return
            assert result == turn.steps[-1].action_result
        await turn.end()


class FilterHistory(Plugin):
    @hook(PrepareRequest)
    async def replace_input(self, _event, next_):
        request = await next_()
        return replace(request, messages=(UserMessage("admitted"),))

    @hook(PrepareDelegation)
    async def narrow(self, event, next_):
        messages = await next_()
        assert event.target == "editor"
        assert [m.text for m in messages] == ["admitted"]
        return (UserMessage("shareable"),)


async def test_named_target_runs_with_only_the_filtered_fork():
    editor = ScriptedModel(["Short version"])
    agent = Agent(
        loop=DispatchLoop(),
        plugins=[Subagents({"editor": Agent(model=editor)}), FilterHistory()],
    )
    async with agent.session() as session:
        result = await session.run("sensitive")
        assert session.model_request_count == 0
        assert len(session.children) == 1
        assert json.loads(result.tool_calls[0][1].content)["text"] == "Short version"
    assert [m.text for m in editor.requests[0].messages] == ["shareable", "Summarize"]


async def test_model_requested_forks_also_use_the_approved_history():
    editor = ScriptedModel(["done"])
    parent = ScriptedModel(
        [call(Subagents.delegate, agent="editor", task="Review", fork=True), "ok"]
    )
    agent = Agent(
        model=parent,
        plugins=[Subagents({"editor": Agent(model=editor)}), FilterHistory()],
    )
    await agent.run("sensitive")
    assert [m.text for m in editor.requests[0].messages] == ["shareable", "Review"]


class Editorial(Plugin, needs=(SessionContext,)):
    def __init__(self, editor: Agent) -> None:
        super().__init__()
        self.editor = editor

    async def setup(self, scope: PluginScope) -> None:
        self.worker = Delegation(scope, self.editor, name="editor")

    @hook(ResolveDelegation)
    def resolve(self, event: ResolveDelegation) -> ToolCall | None:
        if event.target != "editor":
            return None
        return ToolCall("edit", {"task": event.task, "fork": event.fork})

    @tool
    async def edit(self, task: str, *, fork: bool, context: Inject[ToolContext]) -> ToolResult:
        return await self.worker.run(task, context=context, fork=fork)


async def test_external_plugin_can_supply_a_delegation_and_review_its_answer():
    class Review(Plugin):
        @hook(ReviewToolResult)
        async def review(self, _event, next_):
            result = await next_()
            return replace(result, content="approved")

    editor = ScriptedModel(["private draft"])
    agent = Agent(loop=DispatchLoop(), plugins=[Editorial(Agent(model=editor)), Review()])
    result = await agent.run("input")
    assert result.tool_calls[0][1].content == "approved"
    assert [m.text for m in editor.requests[0].messages] == ["input", "Summarize"]


async def test_denial_stops_custom_delegation_before_child_startup():
    editor = ScriptedModel([])
    agent = Agent(
        loop=DispatchLoop(),
        approvals=Approvals(deny=[Editorial.edit]),
        plugins=[Editorial(Agent(model=editor))],
    )
    async with agent.session() as session:
        result = await session.run("input")
        assert result.tool_calls[0][1].status == ToolStatus.DENIED
        assert not session.children
    assert not editor.requests


async def test_unknown_delegation_target_fails_before_tool_execution():
    with pytest.raises(ConfigError, match="No plugin handles delegation to 'editor'"):
        await Agent(loop=DispatchLoop()).run("go")
