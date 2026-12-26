from dataclasses import replace

import pytest
from pydantic import BaseModel, ValidationError

from harnessed import Agent, Approvals, Decision, FinalStepPolicy, Limits, Plugin, hook, tool
from harnessed.errors import DeclarationError
from harnessed.events import (
    AssistantMessageEvent,
    ModelRequestedEvent,
    ModelUsageRecordedEvent,
    StepToolsSelectedEvent,
    TurnOutcome,
)
from harnessed.hooks import (
    CallTools,
    DecideStep,
    Next,
    PrepareRequest,
    PreStep,
    StepAction,
    StreamModel,
    UseModel,
)
from harnessed.models import (
    AssistantMessage,
    GenerationSettings,
    ModelInfo,
    ModelUsage,
    StopReason,
    ToolCall,
    ToolMessage,
    ToolRequirement,
    ToolStatus,
    UserMessage,
)
from harnessed.testing import ScriptedModel, call, reply
from tests._audit import Audit, roundtrip


class Inventory(Plugin):
    @tool(readonly=True)
    async def stock(self, sku: int) -> str:
        return f"{sku} in stock"


def lookup(sku: int) -> ToolCall:
    return ToolCall("stock", {"sku": sku})


class LookupFirst(Plugin):
    @hook(DecideStep)
    async def select(self, event: DecideStep, next_: Next[StepAction]) -> StepAction:
        if event.step == 1:
            return CallTools((lookup(1), lookup(2)))
        return await next_()


async def test_local_batch_follows_input_and_feeds_the_default_model_once():
    choices = []
    streams = []

    async def observe(event, next_):
        event.session.observe(UserMessage("snapshot"), source="inventory")
        return await next_()

    async def inspect_action(event, next_):
        action = await next_()
        choices.append((event.step, event.budget.remaining_steps, event.session.messages, action))
        return action

    async def track_stream(event, next_):
        streams.append(event.model)
        return await next_()

    model = ScriptedModel(["done"])
    async with Agent(model=model, plugins=[Inventory()]).session() as session:
        audit = Audit(session)
        session.scope.on(PreStep, observe)
        session.scope.on(DecideStep, inspect_action)
        session.scope.on(StreamModel, track_stream)
        async with session.mount(LookupFirst()):
            result = await session.run("check", max_steps=2)
        assert session.model_request_count == len(model.requests) == 1
        assert session.messages == result.messages
    assert streams == [model]
    assert result.completed and result.text == "done"
    first, second = choices
    assert first[:2] == (1, 2)
    assert [message.text for message in first[2][-2:]] == ["check", "snapshot"]
    assert isinstance(first[3], CallTools)
    assert second[:2] == (2, 1) and second[3] == UseModel()
    (selected,) = (e for e in result.events if isinstance(e, StepToolsSelectedEvent))
    assert roundtrip(selected) == selected
    assert selected.message.tool_calls == first[3].calls
    assert sum(isinstance(e, AssistantMessageEvent) for e in result.events) == 1
    assert audit.turns[0].steps[0].request is None
    assert audit.turns[0].steps[0].response == selected.message
    history = model.requests[0].messages
    assert selected.message in history
    results = [m for m in history if isinstance(m, ToolMessage)]
    assert [m.tool_call_id for m in results] == [c.id for c in selected.message.tool_calls]
    assert [m.text for m in results] == ["1 in stock", "2 in stock"]


async def test_model_override_supplies_settings_usage_and_native_output_after_local_tools():
    class Answer(BaseModel):
        count: int

    primary = ScriptedModel([])
    other = ScriptedModel(
        [reply('{"count":2}', usage=ModelUsage(7, 3))],
        info=ModelInfo("other", supports_structured_output=True),
        settings=GenerationSettings(temperature=0.25),
    )

    async def route(event, next_):
        if event.step == 2:
            return UseModel(other)
        return await next_()

    async with Agent(model=primary, plugins=[Inventory(), LookupFirst()]).session() as session:
        session.scope.on(DecideStep, route)
        result = await session.run("check", output=Answer)
        assert result.require_output() == Answer(count=2)
        assert not primary.requests
        assert other.requests[0].settings.temperature == 0.25
        (requested,) = (e for e in result.events if isinstance(e, ModelRequestedEvent))
        (usage,) = (e for e in result.events if isinstance(e, ModelUsageRecordedEvent))
        assert requested.model == usage.model == other.info
        assert result.usage == ModelUsage(7, 3)


async def test_routing_a_tool_request_returns_to_the_configured_model_in_the_same_turn():
    primary = ScriptedModel(["done"])
    planner = ScriptedModel([call("stock", sku=4)], info=ModelInfo("planner"))

    async def route(event, next_):
        if event.step == 1:
            return UseModel(planner)
        return await next_()

    async with Agent(model=primary, plugins=[Inventory()]).session() as session:
        session.scope.on(DecideStep, route)
        result = await session.run("check")
    assert result.completed
    assert [e.model for e in result.events if isinstance(e, ModelRequestedEvent)] == [
        planner.info,
        primary.info,
    ]
    assert primary.requests[0].messages[-1].text == "4 in stock"


@pytest.mark.parametrize(
    "decision, expected", [(Decision.DENY, ToolStatus.DENIED), (Decision.ALLOW, ToolStatus.OK)]
)
async def test_local_tools_obey_approvals_and_count_towards_the_step_limit(decision, expected):
    model = ScriptedModel([])
    result = await Agent(
        model=model, plugins=[Inventory(), LookupFirst()], approvals=Approvals(default=decision)
    ).run("check", max_steps=1)
    assert not model.requests
    assert result.outcome is TurnOutcome.MAX_STEPS
    assert result.stop_reason is StopReason.TOOL_CALLS
    assert result.usage == ModelUsage(0)
    assert [value.status for _, value in result.tool_calls] == [expected, expected]


async def test_local_arguments_use_normal_tool_validation():
    async with Agent(model=ScriptedModel(["done"]), plugins=[Inventory()]).session() as session:

        async def bad_call(event, next_):
            if event.step == 1:
                return CallTools((ToolCall("stock"),))
            return await next_()

        session.scope.on(DecideStep, bad_call)
        result = await session.run("check")
    assert result.tool_calls[0][1].status is ToolStatus.ERROR
    assert result.completed


@pytest.mark.parametrize("hide", [True, False])
async def test_local_selection_respects_the_prepared_tool_catalog_and_requirement(hide):
    async def restrict(_event, next_):
        request = await next_()
        if hide:
            return replace(request, tools=())
        return replace(request, tool_requirement=ToolRequirement.no_tool())

    async with Agent(
        model=ScriptedModel([]), plugins=[Inventory(), LookupFirst()]
    ).session() as session:
        session.scope.on(PrepareRequest, restrict)
        with pytest.raises(DeclarationError, match=r"unavailable tool|requirement excludes"):
            await session.run("check")
        assert not session.last(StepToolsSelectedEvent)


async def test_local_calls_cannot_reuse_ids_from_earlier_steps():
    batch = CallTools((lookup(1),))
    async with Agent(model=ScriptedModel([]), plugins=[Inventory()]).session() as session:
        session.scope.on(DecideStep, lambda _event, _next: batch)
        with pytest.raises(DeclarationError, match="fresh call IDs"):
            await session.run("check", max_steps=2)


def test_local_selection_requires_a_nonempty_batch_with_distinct_ids():
    with pytest.raises(DeclarationError, match="nonempty batch"):
        CallTools(())
    item = lookup(1)
    with pytest.raises(DeclarationError, match="distinct"):
        CallTools((item, item))
    with pytest.raises(DeclarationError, match="nonempty call IDs"):
        CallTools((ToolCall("stock", id=""),))


async def test_invalid_decision_never_falls_through_to_the_model():
    async with Agent(model=ScriptedModel([])).session() as session:
        session.scope.on(DecideStep, lambda _event, _next: lookup(1))
        with pytest.raises(DeclarationError, match="UseModel or CallTools"):
            await session.run("check")
        assert session.model_request_count == 0


def test_a_local_step_cannot_inject_an_answer():
    with pytest.raises(ValidationError, match="tool-only"):
        StepToolsSelectedEvent(AssistantMessage("done", tool_calls=(lookup(1),)))


async def test_reserved_summary_cannot_be_replaced_by_a_local_decision():
    steps = []

    def always(event, _next):
        steps.append(event.step)
        return CallTools((lookup(1),))

    model = ScriptedModel(["summary"])
    limits = Limits(max_steps=2, final_step=FinalStepPolicy.SUMMARIZE)
    async with Agent(model=model, plugins=[Inventory(), limits]).session() as session:
        session.scope.on(DecideStep, always)
        result = await session.run("check")
    assert steps == [1]
    assert result.text == "summary" and result.outcome is TurnOutcome.MAX_STEPS
    assert model.requests[0].tool_requirement == ToolRequirement.no_tool()
