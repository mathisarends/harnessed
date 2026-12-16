from dataclasses import replace

import pytest
from pydantic import BaseModel

from harnessed import Agent, FinalStepPolicy, Plugin, StepLimit, hook, tool
from harnessed.errors import OutputUnavailable
from harnessed.events import (
    ModelRequestedEvent,
    OutputValidatedEvent,
    OutputValidationFailedEvent,
    ToolExecutionStartedEvent,
)
from harnessed.hooks import PrepareRequest, PreStep, ToolPolicy, TurnStopping
from harnessed.models import (
    ModelChunk,
    ModelInfo,
    ModelUsage,
    StopReason,
    ToolCall,
    ToolDefinition,
    ToolRequirement,
    ToolStatus,
)
from harnessed.testing import CallbackModel, ScriptedModel, call
from tests._audit import Audit


class Answer(BaseModel):
    value: int


async def test_final_step_reserves_one_step_and_blocks_calls_even_if_the_model_ignores_no_tool():
    executed = []
    policies = []
    progress = []

    class Tools(Plugin):
        @tool(readonly=True)
        async def work(self) -> str:
            executed.append(True)
            return "some progress"

        @hook(PreStep)
        async def before(self, event, next_):
            progress.append(
                (
                    event.budget.step,
                    event.budget.max_steps,
                    event.budget.remaining_steps,
                    event.budget.is_last_step,
                    event.budget.is_final_step,
                )
            )
            return await next_()

        @hook(ToolPolicy)
        async def policy(self, event, next_):
            policies.append(event.call.name)
            return await next_()

        @hook(TurnStopping)
        async def keep_going(self, event) -> bool:
            pytest.fail("A forced summary cannot be reopened by TurnStopping")

    async def respond(request):
        if request.tool_requirement == ToolRequirement.no_tool():
            yield ModelChunk(text="Some progress; more work remains.")
        yield ModelChunk(tool_call=ToolCall("work"))

    model = CallbackModel(respond)
    result = await Agent(
        model=model,
        plugins=[Tools(), StepLimit(max_steps=8, final_step=FinalStepPolicy.SUMMARIZE)],
    ).run("go", max_steps=2)
    assert executed == [True] and policies == ["work"]
    assert progress == [(1, 2, 2, False, False), (2, 2, 1, True, True)]
    assert result.text == "Some progress; more work remains."
    assert result.stop_reason is StopReason.MAX_STEPS and not result.completed
    assert len(model.requests) == 2
    first, final = model.requests
    assert first.tools and final.tools == first.tools
    assert final.tool_requirement == ToolRequirement.no_tool()
    assert final.messages[: len(first.messages)] == first.messages
    assert "final available step" in final.messages[-1].text
    assert [value.status for _, value in result.tool_calls] == [ToolStatus.OK, ToolStatus.SKIPPED]
    assert sum(isinstance(e, ToolExecutionStartedEvent) for e in result.events) == 1


@pytest.mark.parametrize("native", [False, True])
async def test_single_reserved_step_returns_text_without_validating_a_structured_answer(native):
    class Reconfigure(Plugin):
        @hook(PrepareRequest)
        async def configure(self, event, next_):
            request = await next_()
            return replace(request, tools=(ToolDefinition("injected", "Injected tool", {}),))

    async def respond(request):
        yield ModelChunk(text="Incomplete: no data yet.")
        yield ModelChunk(tool_call=ToolCall("final_answer", {"value": 42}))
        yield ModelChunk(tool_call=ToolCall("injected"))

    model = CallbackModel(respond, info=ModelInfo("test", supports_structured_output=native))
    result = await Agent(
        model=model,
        plugins=[Reconfigure(), StepLimit(max_steps=1, final_step=FinalStepPolicy.SUMMARIZE)],
    ).run("go", output=Answer)
    assert result.text == "Incomplete: no data yet." and not result.completed
    request = model.requests[0]
    assert [tool.name for tool in request.tools] == ["injected"]
    assert request.tool_requirement == ToolRequirement.no_tool()
    assert request.output_schema is None
    assert not any(
        isinstance(e, OutputValidatedEvent | OutputValidationFailedEvent) for e in result.events
    )
    with pytest.raises(OutputUnavailable):
        _ = result.output
    assert all(value.status is ToolStatus.SKIPPED for _, value in result.tool_calls)


async def test_early_structured_completion_keeps_the_declared_contract():
    model = ScriptedModel([[ModelChunk(tool_call=ToolCall("final_answer", {"value": 42}))]])
    result = await Agent(
        model=model, plugins=[StepLimit(max_steps=2, final_step=FinalStepPolicy.SUMMARIZE)]
    ).run("go", output=Answer)
    assert result.completed and result.output == Answer(value=42)
    assert len(model.requests) == 1 and model.requests[0].output_schema is not None


async def test_reserved_summary_is_not_reported_as_a_successful_output_correction():
    model = ScriptedModel(
        ['{"value": "invalid"}', "The requested value could not be established."],
        info=ModelInfo("native", supports_structured_output=True),
    )
    result = await Agent(
        model=model, plugins=[StepLimit(max_steps=2, final_step=FinalStepPolicy.SUMMARIZE)]
    ).run("go", output=Answer)
    requests = [e for e in result.events if isinstance(e, ModelRequestedEvent)]
    assert len(requests) == 2 and requests[1].retry_kind is None
    assert result.text == "The requested value could not be established."
    assert result.stop_reason is StopReason.MAX_STEPS
    with pytest.raises(OutputUnavailable):
        _ = result.output


async def test_token_exhaustion_does_not_start_an_extra_summary_step():
    class Tools(Plugin):
        @tool(readonly=True)
        async def work(self) -> str:
            return "progress"

    model = ScriptedModel(
        [
            [ModelChunk(tool_call=ToolCall("work")), ModelChunk(usage=ModelUsage(10, 2))],
        ]
    )
    result = await Agent(
        model=model,
        plugins=[Tools(), StepLimit(max_steps=3, final_step=FinalStepPolicy.SUMMARIZE)],
    ).run("go", token_budget=10)
    assert len(model.requests) == 1 and result.stop_reason is StopReason.TOKEN_BUDGET


async def test_default_policy_keeps_the_last_step_available_for_normal_completion():
    model = ScriptedModel(["done"])
    result = await Agent(model=model, plugins=[StepLimit(max_steps=1)]).run("go")
    assert result.completed and result.text == "done"
    assert "final available step" not in str(model.requests[0].messages)


async def test_progress_uses_each_turns_effective_limit_without_leaking_overrides():
    progress = []

    class Observe(Plugin):
        @hook(PreStep)
        async def before(self, event, next_):
            progress.append(
                (
                    event.budget.max_steps,
                    event.budget.remaining_steps,
                    event.budget.is_last_step,
                )
            )
            return await next_()

    async with Agent(
        model=ScriptedModel(["first", "second"]), plugins=[Observe(), StepLimit(max_steps=5)]
    ).session() as session:
        session_audit = Audit(session)
        await session.run("one", max_steps=1)
        await session.run("two")
        assert [turn.start.limits.max_steps for turn in session_audit.turns] == [1, 5]
    assert progress == [(1, 1, True), (5, 5, False)]


@pytest.mark.parametrize("policy", [FinalStepPolicy.NONE, FinalStepPolicy.SUMMARIZE])
async def test_request_hooks_see_turn_progress_and_the_last_tool_step(policy):
    seen = []

    class Progress(Plugin):
        @hook(PrepareRequest)
        async def prepare(self, event, next_):
            seen.append(event.budget)
            return await next_()

        @tool
        async def work(self) -> str:
            return "worked"

    summarize = policy is FinalStepPolicy.SUMMARIZE
    last = "summary" if summarize else call("work")
    model = ScriptedModel([call("work"), call("work"), last])
    agent = Agent(model=model, plugins=[Progress(), StepLimit(max_steps=3, final_step=policy)])
    result = await agent.run("go")
    assert {progress.turn_id for progress in seen} == {result.turn_id}
    assert {progress.last_tool_step for progress in seen} == {2 if summarize else 3}
    assert [(p.step, p.remaining_steps, p.is_final_step) for p in seen] == [
        (1, 3, False),
        (2, 2, False),
        (3, 1, summarize),
    ]
    enabled = [request.tool_requirement != ToolRequirement.no_tool() for request in model.requests]
    assert enabled == [True, True, not summarize]
