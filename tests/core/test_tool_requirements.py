from dataclasses import replace

import pytest

from harnessed import Agent, ContextStrategy, FinalStepPolicy, Plugin, StepLimit, hook, tool
from harnessed.events import Model
from harnessed.events.codec import builtin_codec
from harnessed.hooks import PrepareRequest
from harnessed.models import (
    ModelRequest,
    ToolDefinition,
    ToolRequirement,
    ToolRequirementMode,
    UserMessage,
)
from harnessed.testing import ScriptedModel, call

LOOKUP = ToolDefinition("lookup", "Look something up.", {"type": "object", "properties": {}})


class Lookup(Plugin):
    @tool
    async def lookup(self) -> str:
        return "found"


class RequireLookupFirst(Plugin):
    @hook(PrepareRequest)
    async def _first_step(self, event, next_):
        request = await next_()
        if event.step != 1:
            return request
        return replace(request, tool_requirement=ToolRequirement.tool("lookup"))


@pytest.mark.parametrize(
    ("requirement", "mode", "name"),
    [
        (ToolRequirement(), ToolRequirementMode.AUTO, None),
        (ToolRequirement.auto(), ToolRequirementMode.AUTO, None),
        (ToolRequirement.any_tool(), ToolRequirementMode.ANY, None),
        (ToolRequirement.no_tool(), ToolRequirementMode.NONE, None),
        (ToolRequirement.tool("lookup"), ToolRequirementMode.TOOL, "lookup"),
    ],
)
def test_requirements_name_a_tool_exactly_when_they_require_one(requirement, mode, name):
    assert (requirement.mode, requirement.name) == (mode, name)


@pytest.mark.parametrize(
    ("mode", "name"),
    [(ToolRequirementMode.TOOL, None), (ToolRequirementMode.ANY, "lookup")],
)
def test_requirements_reject_a_name_that_does_not_fit_their_mode(mode, name):
    with pytest.raises(ValueError, match="names a tool exactly when"):
        ToolRequirement(mode, name)


def test_requests_default_to_leaving_the_choice_to_the_model():
    assert ModelRequest((UserMessage("hi"),)).tool_requirement == ToolRequirement.auto()


@pytest.mark.parametrize(
    ("tools", "requirement", "message"),
    [
        ((LOOKUP,), ToolRequirement.tool("search"), "'search' is not among the request's tools"),
        ((), ToolRequirement.any_tool(), "requires a tool call needs tools"),
    ],
)
def test_requests_reject_a_requirement_their_tools_cannot_meet(tools, requirement, message):
    with pytest.raises(ValueError, match=message):
        ModelRequest((UserMessage("hi"),), tools, tool_requirement=requirement)


def test_requests_without_tools_may_rule_out_tool_calls():
    request = ModelRequest((UserMessage("hi"),), tool_requirement=ToolRequirement.no_tool())
    assert request.tool_requirement.mode is ToolRequirementMode.NONE


async def test_a_prepare_request_hook_requires_a_tool_for_one_step_and_the_audit_keeps_it():
    model = ScriptedModel([call("lookup"), "done"])
    result = await Agent(model=model, plugins=[Lookup(), RequireLookupFirst()]).run("Find it")
    recorded = [event.request for event in result.events if isinstance(event, Model.RequestedEvent)]

    assert result.text == "done"
    assert model.requests[0].tools == model.requests[1].tools
    assert [request.tool_requirement for request in model.requests] == [
        ToolRequirement.tool("lookup"),
        ToolRequirement.auto(),
    ]
    assert [request.tool_requirement for request in recorded] == [
        ToolRequirement.tool("lookup"),
        ToolRequirement.auto(),
    ]


def test_recorded_requests_keep_their_requirement_through_the_codec():
    codec = builtin_codec()
    request = ModelRequest(
        (UserMessage("hi"),), (LOOKUP,), tool_requirement=ToolRequirement.tool("lookup")
    )
    event = Model.RequestedEvent(request, model=ScriptedModel([]).info, request_id="request")
    assert codec.decode(codec.encode(event)).request.tool_requirement == ToolRequirement.tool(
        "lookup"
    )


async def test_the_reserved_summary_keeps_definitions_and_overrides_a_forced_call():
    class ForceAfterPreparation(ContextStrategy):
        async def prepare(self, request, *, model):
            if request.tool_requirement == ToolRequirement.no_tool():
                return replace(request, tool_requirement=ToolRequirement.tool("lookup"))
            return request

    class RequireAnyTool(Plugin):
        @hook(PrepareRequest)
        async def _always(self, event, next_):
            request = await next_()
            return replace(request, tool_requirement=ToolRequirement.any_tool())

    model = ScriptedModel([call("lookup"), "summary"])
    result = await Agent(
        model=model,
        context=ForceAfterPreparation(),
        plugins=[
            Lookup(),
            RequireAnyTool(),
            StepLimit(max_steps=2, final_step=FinalStepPolicy.SUMMARIZE),
        ],
    ).run("Find it")

    assert result.text == "summary"
    assert model.requests[0].tool_requirement == ToolRequirement.any_tool()
    assert model.requests[1].tools == model.requests[0].tools
    assert model.requests[1].tool_requirement == ToolRequirement.no_tool()
