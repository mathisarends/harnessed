import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from enum import StrEnum

import pytest
from pydantic import BaseModel, field_validator

from harnessed import (
    Agent,
    ApprovalRules,
    Approvals,
    Context,
    Decision,
    Limits,
    Plugin,
    PluginScope,
    ReActLoop,
    tool,
)
from harnessed.events import (
    OutputValidatedEvent,
    SubagentApprovalRequestedEvent,
    SubagentStartedEvent,
    SubagentStatus,
    TurnOutcome,
)
from harnessed.models import (
    InputOrigin,
    ModelChunk,
    ModelInfo,
    ModelUsage,
    StopReason,
    ToolCall,
    ToolMessage,
    ToolStatus,
    UserMessage,
)
from harnessed.plugins import AgentTool, Subagents
from harnessed.sessions import SessionState, TokenBudget
from harnessed.testing import CallbackModel, ScriptedModel
from tests._commits import CommitRecorder
from tests._coordination import release_on_exit
from tests._skills import own_tools


class Review(BaseModel):
    score: int
    category: str = "code"


class Action(StrEnum):
    REVIEW = "review"
    RESEARCH = "research"


class Inspect(Plugin):
    @tool
    async def inspect(self) -> str:
        return "Inspected"


def _call(name="review", task="Check", **options):
    return ModelChunk(tool_call=ToolCall(name, {"task": task}, **options))


def _answer(**fields):
    return [ModelChunk(tool_call=ToolCall("final_answer", fields))]


def _parent(*plugins, calls=None, **options):
    model = ScriptedModel([calls or [_call()], "Finished"])
    return Agent(model=model, plugins=plugins, **options)


async def test_parent_sees_only_named_tools_and_child_gets_its_own_task_and_tools():
    model = ScriptedModel([[_call("research", "Investigate"), _call()], "Done"])
    research = ScriptedModel([[ModelChunk(tool_call=ToolCall("inspect"))], "Found it"])
    reviewer = Agent(model=ScriptedModel(["Looks good"]))
    researcher = Agent(model=research, instructions="Research carefully", plugins=[Inspect()])
    parent = Agent(
        model=model,
        instructions="Private instructions",
        plugins=[
            AgentTool(reviewer, name="review", description="Review a change."),
            AgentTool(researcher, name="research"),
        ],
    )
    async with parent.session() as session:
        result = await session.run("Private user message")
        tools = {item.name: item for item in own_tools(model.requests[0].tools)}
        assert set(tools) == {"research", "review"}
        assert session.tools["review"] == tools["review"]
        assert tools["review"].description == "Review a change."
        for definition in tools.values():
            assert tuple(definition.parameters["required"]) == ("task",)
            assert tuple(definition.parameters["properties"]) == ("task",)
            assert definition.parameters["properties"]["task"]["type"] == "string"
        assert "Available agents:" not in str(model.requests[0].messages)
        assert "Use spawn" not in str(model.requests[0].messages)
        assert {child.agent for child in session.children} == {"review", "research"}
    replies = [m.text for m in model.requests[1].messages if isinstance(m, ToolMessage)]
    assert replies == ["Found it", "Looks good"]
    assert all(value.status is ToolStatus.OK for _, value in result.tool_calls)
    first = research.requests[0]
    assert [item.name for item in own_tools(first.tools)] == ["inspect"]
    assert "Research carefully" in str(first.messages)
    assert "Private" not in str(first.messages)
    (task,) = [m for m in first.messages if isinstance(m, UserMessage)]
    assert task.text == "Investigate" and task.origin is InputOrigin.SUBAGENT


@pytest.mark.parametrize("native", [True, False])
async def test_structured_output_is_validated_once_then_replayed_as_json(native):
    validations = []

    class Scored(Review):
        @field_validator("score")
        @classmethod
        def increment(cls, value):
            validations.append(value)
            return value + 1

    responses = (
        ['{"score":"bad"}', '{"score":2}'] if native else [_answer(score="bad"), _answer(score=2)]
    )
    model = ScriptedModel(
        responses, info=ModelInfo("specialist", supports_structured_output=native)
    )
    child = Agent(model=model)
    plugin = AgentTool(child, name="review", output=Scored)
    store = CommitRecorder(documents=True)
    call = _call(id="stable")
    async with _parent(plugin, calls=[call]).session(id="parent", store=store) as session:
        first = await session.run("Review")
        (snapshot,) = session.children
        assert snapshot.status is SubagentStatus.COMPLETED
        assert json.loads(snapshot.text) == {"score": 3, "category": "code"}
        assert first.tool_calls[0][1].text == snapshot.text
        assert first.tool_calls[0][1].status is ToolStatus.OK
    assert store.checkpoint(snapshot.id).parent.call_id == "stable"
    assert any(isinstance(event, OutputValidatedEvent) for event in store.events(snapshot.id))
    assert all(request.output_schema is not None for request in model.requests)
    async with _parent(plugin, calls=[call]).session(id="parent", store=store) as restored:
        second = await restored.run("Repeat")
        assert second.tool_calls == first.tool_calls
        assert restored.children == (snapshot,)
    assert validations == [2]
    assert len(model.requests) == 2


async def test_non_object_result_drops_the_structured_answer_wrapper():
    child = Agent(model=ScriptedModel([_answer(output=["a", "b"])]))
    parent = _parent(AgentTool(child, name="review", output=list[str]))
    result = await parent.run("Review")
    assert json.loads(result.tool_calls[0][1].text) == ["a", "b"]


async def test_text_factory_keeps_the_original_submit_contract():
    specialist = Agent(model=ScriptedModel(["Custom answer"]))

    class TextRuntime:
        def __init__(self, session):
            self.session = session

        def __getattr__(self, name):
            return getattr(self.session, name)

        async def submit(self, content, *, max_steps, token_budget):
            return await self.session.submit(
                content, max_steps=max_steps, token_budget=token_budget
            )

    class Factory:
        @asynccontextmanager
        async def child_session(self, request):
            async with specialist.child_session(request) as session:
                yield TextRuntime(session)

    result = await _parent(AgentTool(Factory(), name="review")).run("Review")
    assert result.tool_calls[0][1].text == "Custom answer"


async def test_oversized_structured_answer_cannot_be_truncated_into_invalid_json():
    child = Agent(model=ScriptedModel([_answer(output="x" * 300)]))
    parent = _parent(
        AgentTool(child, name="review", output=str), context=Context(max_tool_output_chars=256)
    )
    result = await parent.run("Review")
    reply = result.tool_calls[0][1]
    assert reply.status is ToolStatus.ERROR
    assert "output limit" in reply.text
    assert reply.truncation is None


@pytest.mark.parametrize(
    ("responses", "output", "status"),
    [
        pytest.param([], None, SubagentStatus.FAILED, id="model-failure"),
        pytest.param(["   "], None, SubagentStatus.FAILED, id="blank-text"),
        pytest.param(["unverified"], Review, SubagentStatus.FAILED, id="no-output"),
        pytest.param([_answer(score="bad")], Review, SubagentStatus.FAILED, id="invalid-output"),
        pytest.param(
            [[ModelChunk(text="partial", stop_reason=StopReason.MAX_TOKENS)]],
            None,
            SubagentStatus.LIMITED,
            id="truncated",
        ),
    ],
)
async def test_unusable_answers_do_not_become_successful_tool_results(responses, output, status):
    child = Agent(model=ScriptedModel(responses), loop=ReActLoop(output_retries=0))
    parent = _parent(AgentTool(child, name="review", output=output))
    result = await parent.run("Review")
    assert result.state.children[0].status is status
    reply = result.tool_calls[0][1]
    assert reply.status is ToolStatus.ERROR
    assert "partial" not in reply.text and "unverified" not in reply.text


@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param({}, id="missing"),
        pytest.param({"task": " "}, id="blank"),
        pytest.param({"task": 7}, id="wrong-type"),
        pytest.param({"task": "Review", "agent": "other"}, id="unexpected-agent"),
    ],
)
async def test_bad_arguments_never_start_a_child(arguments):
    model = ScriptedModel([])
    plugin = AgentTool(Agent(model=model), name="review")
    result = await _parent(plugin, calls=[ModelChunk(tool_call=ToolCall("review", arguments))]).run(
        "Review"
    )
    assert result.tool_calls[0][1].status is ToolStatus.ERROR
    assert not result.state.children and not model.requests


async def test_parent_approval_policy_selects_each_tool_and_routes_child_questions():
    questions = []

    def deny(request):
        questions.append(request)
        return request.deny()

    model = ScriptedModel([[ModelChunk(tool_call=ToolCall("inspect"))], "Blocked"])
    child = Agent(
        model=model,
        plugins=[Inspect()],
        approvals=Approvals(default=Decision.ASK, approver=lambda _: pytest.fail("Child approved")),
    )
    parent = _parent(
        AgentTool(child, name="review", action=Action.REVIEW),
        AgentTool(child, name="research", action=Action.RESEARCH),
        calls=[_call(), _call("research")],
        approvals=Approvals(rules=ApprovalRules(allow=[Action.REVIEW]), approver=deny),
    )
    result = await parent.run("Review")
    assert [reply.status for _, reply in result.tool_calls] == [ToolStatus.OK, ToolStatus.DENIED]
    (snapshot,) = result.state.children
    (question,) = questions
    assert question.scope.startswith(f"subagent:{snapshot.id}:")
    assert question.call.name == "inspect"
    assert any(isinstance(event, SubagentApprovalRequestedEvent) for event in result.events)
    assert model.requests[-1].messages[-1].status is ToolStatus.DENIED


async def test_multiple_names_and_sessions_share_the_definition_but_not_history_or_admissions():
    async def echo(request):
        (message,) = [item for item in request.messages if isinstance(item, UserMessage)]
        yield ModelChunk(text=message.text)

    child = Agent(model=CallbackModel(echo))
    plugins = [AgentTool(child, name=name) for name in ("review", "research")]
    calls = [_call("review" if i % 2 else "research", str(i), id=f"call-{i}") for i in range(17)]
    parent = Agent(model=ScriptedModel([calls, "One", calls, "Two"]), plugins=plugins)
    for prompt in ("First", "Second"):
        result = await parent.run(prompt)
        assert len(result.state.children) == 16
        assert [reply.text for _, reply in result.tool_calls[:16]] == [str(i) for i in range(16)]
        assert "call limit" in result.tool_calls[-1][1].text


async def test_named_tools_and_subagents_share_slots_admissions_and_token_reservations():
    started, release = asyncio.Event(), asyncio.Event()
    caps = []

    async def work(request):
        caps.append(request.settings.max_tokens)
        started.set()
        await release.wait()
        yield ModelChunk(text="Done", usage=ModelUsage(100, 50))

    child = Agent(model=CallbackModel(work))
    delegate = ModelChunk(tool_call=ToolCall("delegate", {"agent": "helper", "task": "Check"}))
    parent = _parent(
        AgentTool(child, name="review"),
        Subagents({"helper": child}, max_parallel=1, max_calls=3, token_budget=5_000),
        AgentTool(child, name="research"),
        calls=[_call(), delegate, _call("research"), _call()],
        limits=Limits(token_budget=20_000),
    )
    admitted = asyncio.Event()
    calls = []

    def observe(event: SubagentStartedEvent):
        calls.append(event.call_id)
        if len(calls) == 3:
            admitted.set()

    async with asyncio.timeout(5), parent.session() as session:
        session.scope.on(SubagentStartedEvent, observe)
        handle = await session.submit("Review")
        with release_on_exit(release):
            await admitted.wait()
            await started.wait()
            assert 0 < session.token_budget.reserved <= 5_000
            assert len(caps) == 1
        result = await handle.result()
        assert session.token_budget == TokenBudget(20_000, 450, 0)
        assert session.tree_usage.total_tokens == 450
        assert {item.agent for item in session.children} == {"review", "research", "helper"}
        assert all(item.runtime.token_budget == 5_000 for item in session.children)
        assert "call limit" in result.tool_calls[-1][1].text


@pytest.mark.parametrize(
    ("limits", "reason"),
    [
        pytest.param(Limits(max_steps=1), TurnOutcome.MAX_STEPS, id="steps"),
        pytest.param(Limits(token_budget=5_000), TurnOutcome.TOKEN_BUDGET, id="tokens"),
    ],
)
async def test_child_limits_prevent_returning_partial_work(limits, reason):
    child = Agent(
        model=ScriptedModel([[ModelChunk(tool_call=ToolCall("inspect"), usage=ModelUsage(5_000))]]),
        plugins=[Inspect()],
        limits=limits,
    )
    result = await _parent(AgentTool(child, name="review")).run("Review")
    (run,) = result.state.children
    assert run.status is SubagentStatus.LIMITED
    assert run.runtime.stop_reason is reason
    assert result.tool_calls[0][1].status is ToolStatus.ERROR


async def test_agent_tool_cannot_raise_an_ancestor_depth_limit():
    leaf = ScriptedModel([])
    model = ScriptedModel([[_call("nested")], "Cannot delegate"])
    child = Agent(
        model=model,
        plugins=[
            AgentTool(Agent(model=leaf), name="nested"),
            Subagents({"other": Agent(model=leaf)}, max_depth=10),
        ],
    )
    await _parent(AgentTool(child, name="review")).run("Review")
    assert not leaf.requests
    assert "depth limit" in model.requests[-1].messages[-1].text


@asynccontextmanager
async def _running_child(limits=None):
    started, stopped, cleaned = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def block(request):
        started.set()
        try:
            await asyncio.Event().wait()
            yield ModelChunk(text="unreachable")
        finally:
            stopped.set()

    class Resource(Plugin):
        async def setup(self, scope: PluginScope) -> None:
            scope.effect(cleaned.set)

    child = Agent(model=CallbackModel(block), plugins=[Resource()], limits=limits)
    async with asyncio.timeout(5), _parent().session() as session:
        mount = await session.mount(AgentTool(child, name="review"))
        handle = await session.submit("Review")
        await started.wait()
        yield session, mount, handle
        assert stopped.is_set() and cleaned.is_set()


async def test_parent_abort_drains_child_resources():
    async with _running_child() as (session, _, _):
        await session.abort()
        assert session.children[0].status is SubagentStatus.CANCELLED


async def test_unmount_cancels_the_child_and_removes_the_tool():
    async with _running_child() as (session, mount, handle):
        await mount.aclose()
        assert "review" not in session.tools
        result = await handle.result()
        assert session.children[0].status is SubagentStatus.CANCELLED
        assert result.tool_calls[0][1].status is ToolStatus.CANCELLED


async def test_child_deadline_returns_a_tool_timeout_after_cleanup():
    async with _running_child(Limits(timeout_seconds=0.5)) as (session, _, handle):
        result = await handle.result()
        assert session.children[0].status is SubagentStatus.TIMED_OUT
        assert result.tool_calls[0][1].status is ToolStatus.TIMEOUT


async def test_agent_tool_cannot_be_reached_through_generic_delegation_or_followup():
    child = Agent(model=ScriptedModel(["Private answer"]))
    plugin = AgentTool(child, name="review")
    first = await _parent(plugin, calls=[_call(id="stable")]).run("Review")
    state = SessionState.from_json(first.state.to_json())
    (snapshot,) = state.children
    generic_model = ScriptedModel([])
    generic = Agent(model=generic_model)
    controls = [
        ToolCall(name, {"agent": "review", "task": "Check"}) for name in ("delegate", "spawn")
    ]
    parent = _parent(
        plugin,
        Subagents({"other": generic}),
        calls=[ModelChunk(tool_call=call) for call in controls],
    )
    result = await parent.run("Try controls", state=state)
    assert all(value.status is ToolStatus.ERROR for _, value in result.tool_calls)
    collisions = [
        ToolCall("followup", {"child_id": snapshot.id, "task": "Continue"}),
        ToolCall("wait", {"child_id": snapshot.id}),
        ToolCall("delegate", {"agent": "review", "task": "Check"}, id="stable"),
    ]
    other = _parent(
        Subagents({"review": generic}), calls=[ModelChunk(tool_call=call) for call in collisions]
    )
    blocked = await other.run("Try same name", state=state)
    assert all(response.status is ToolStatus.ERROR for _, response in blocked.tool_calls)
    assert all("Private answer" not in response.text for _, response in blocked.tool_calls)
    assert not generic_model.requests
    assert blocked.state.children == (snapshot,)


async def test_replay_rejects_another_schema_and_interrupted_work_without_retrying():
    call = _call(id="stable")
    model = ScriptedModel([_answer(score=1)])
    child = Agent(model=model)
    plugin = AgentTool(child, name="review", output=Review)
    first = await _parent(plugin, calls=[call]).run("Review")
    state = first.state
    changed = _parent(AgentTool(child, name="review", output=int), calls=[call])
    different = await changed.run("Changed output", state=state)
    assert different.tool_calls[0][1].status is ToolStatus.ERROR
    interrupted = replace(state.children[0], status=SubagentStatus.RUNNING, text="")
    copied = replace(state, children=(interrupted,))
    result = await _parent(plugin, calls=[call]).run("Repeat", state=copied)
    assert result.state.children[0].status is SubagentStatus.INTERRUPTED
    assert result.tool_calls[0][1].status is ToolStatus.ERROR
    assert len(model.requests) == 1
