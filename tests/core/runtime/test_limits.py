import asyncio

import pytest

from harnessed import (
    Agent,
    Approvals,
    Compaction,
    Context,
    Decision,
    FinalStepPolicy,
    Limits,
    Plugin,
    tool,
)
from harnessed.context import every_turns
from harnessed.events import TurnStartedEvent
from harnessed.models import (
    GenerationSettings,
    ModelChunk,
    ModelUsage,
    StopReason,
    ToolCall,
    ToolRequirement,
    ToolStatus,
)
from harnessed.plugins import BudgetHints, Subagents
from harnessed.sessions import TokenBudget
from harnessed.testing import CallbackModel, ScriptedModel

_TEST_TIMEOUT_SECONDS = 5


class Research(Plugin):
    @tool(readonly=True)
    async def work(self) -> str:
        return "Found a source"


def progress(tokens):
    return [ModelChunk(tool_call=ToolCall("work")), ModelChunk(usage=ModelUsage(0, tokens))]


def delegation(name):
    return ModelChunk(tool_call=ToolCall("delegate", {"agent": name, "task": "Check"}))


@pytest.mark.parametrize(
    "options",
    [
        pytest.param({"token_budget": 0}, id="zero-token-budget"),
        pytest.param({"max_steps": -2}, id="negative-max-steps"),
        pytest.param({"timeout_seconds": 0}, id="zero-timeout"),
    ],
)
def test_limits_reject_values_out_of_range(options):
    with pytest.raises(ValueError):
        Limits(**options)


def test_default_steps_cannot_exceed_max_steps():
    with pytest.raises(ValueError, match="default_steps cannot exceed max_steps"):
        Limits(default_steps=30, max_steps=20)


def test_budget_hints_warn_before_they_summarize():
    with pytest.raises(ValueError, match="warn_at"):
        BudgetHints(warn_at=0.95, summarize_at=0.9)


def test_budget_hints_summarize_before_the_budget_is_spent():
    with pytest.raises(ValueError):
        BudgetHints(summarize_at=1)


@pytest.mark.parametrize(
    ("limits", "requested", "expected"),
    [
        (None, None, None),
        (None, 30, 30),
        (Limits(max_steps=20), None, 20),
        (Limits(max_steps=20), 10, 10),
        (Limits(max_steps=20), 30, 20),
        (Limits(default_steps=20), None, 20),
        (Limits(default_steps=20), 10, 10),
        (Limits(default_steps=20), 30, 30),
        (Limits(default_steps=20, max_steps=25), None, 20),
        (Limits(default_steps=20, max_steps=25), 30, 25),
    ],
)
async def test_a_turn_takes_the_run_step_limit_within_the_ceiling(limits, requested, expected):
    async with Agent(model=ScriptedModel(["done"]), limits=limits).session() as session:
        result = await session.run("go", max_steps=requested)
    start = next(event for event in result.events if isinstance(event, TurnStartedEvent))
    assert start.limits.max_steps == expected


async def test_limits_are_ceilings_with_a_fresh_budget_for_each_turn():
    limits = Limits(max_steps=2, token_budget=10_000, final_step=FinalStepPolicy.SUMMARIZE)
    model = ScriptedModel([progress(500), "Interim", "Partial", "Complete"])
    agent = Agent(model=model, limits=limits, plugins=[Research()])
    assert agent.limits is limits and limits in agent.plugins
    async with agent.session() as session:
        first = await session.run("First", max_steps=9, token_budget=20_000)
        assert first.stop_reason is StopReason.MAX_STEPS
        assert session.token_budget == TokenBudget(10_000, 500, 0)
        start = next(e for e in first.events if isinstance(e, TurnStartedEvent))
        assert start.limits.max_steps == 2 and start.limits.token_budget == 10_000
        second = await session.run("Second", max_steps=1, token_budget=3_000)
        assert second.stop_reason is StopReason.MAX_STEPS
        assert session.token_budget == TokenBudget(3_000, 0, 0)
        last = await session.run("Third")
        assert last.completed and last.text == "Complete"
        assert session.token_budget == TokenBudget(10_000, 0, 0)
    assert model.requests[0].tools and all(
        r.tools == model.requests[0].tools for r in model.requests
    )
    assert [r.tool_requirement for r in model.requests] == [
        ToolRequirement.auto(),
        ToolRequirement.no_tool(),
        ToolRequirement.no_tool(),
        ToolRequirement.auto(),
    ]


async def test_budget_hints_warn_then_force_one_tool_free_summary():
    responses = iter(
        [
            progress(8_000),
            progress(1_500),
            [ModelChunk(text="Partial findings"), *progress(100)],
        ]
    )

    async def respond(request):
        for chunk in next(responses):
            yield chunk

    model = CallbackModel(respond)
    agent = Agent(
        model=model, limits=Limits(token_budget=10_000), plugins=[Research(), BudgetHints()]
    )
    async with agent.session() as session:
        result = await session.run("Investigate")
        assert session.token_budget == TokenBudget(10_000, 9_600, 0)
        assert all("prepare to conclude" not in m.text for m in session.messages)
    first, warning, final = model.requests
    assert "prepare to conclude" not in str(first.messages)
    assert "2,000" in warning.messages[-1].text
    assert "prepare to conclude" in warning.messages[-1].text
    assert warning.tools and 0 < warning.settings.max_tokens < 1_500
    assert "final available step" in final.messages[-1].text
    assert "reserved for the final response" in final.messages[-1].text
    assert first.tools == warning.tools == final.tools
    assert warning.tool_requirement == ToolRequirement.auto()
    assert final.tool_requirement == ToolRequirement.no_tool()
    assert warning.messages[: len(first.messages)] == first.messages
    assert final.messages[: len(warning.messages) - 1] == warning.messages[:-1]
    assert final.output_schema is None
    assert 0 < final.settings.max_tokens < 500
    assert result.text == "Partial findings" and result.stop_reason is StopReason.TOKEN_BUDGET
    assert result.tool_calls[-1][1].status is ToolStatus.SKIPPED


async def test_limits_without_hints_preserve_smaller_generation_caps_and_plain_prompts():
    model = ScriptedModel([progress(8_000), "Finished"])
    agent = Agent(model=model, limits=Limits(token_budget=10_000), plugins=[Research()])
    settings = GenerationSettings(max_tokens=100)
    result = await agent.run("Work", settings=settings)
    assert result.completed
    assert all(r.settings.max_tokens == 100 for r in model.requests)
    assert not any("prepare to conclude" in str(r.messages) for r in model.requests)


async def test_an_unaffordable_prompt_stops_before_transport():
    model = ScriptedModel([])
    result = await Agent(model=model, limits=Limits(token_budget=20)).run("large" * 100)
    assert result.stop_reason is StopReason.TOKEN_BUDGET
    assert not model.requests


@pytest.mark.parametrize("output", [None, int])
async def test_early_summary_when_the_next_work_request_would_use_the_reserve(output):
    model = ScriptedModel([progress(4_990), "No more time for research"])
    agent = Agent(
        model=model,
        limits=Limits(token_budget=10_000),
        plugins=[Research(), BudgetHints(warn_at=0.4, summarize_at=0.5)],
    )
    result = await agent.run("Work", output=output)
    assert result.stop_reason is StopReason.TOKEN_BUDGET
    work, final = model.requests
    assert any(tool.name == "final_answer" for tool in work.tools) == (output is not None)
    assert final.tools == tuple(tool for tool in work.tools if tool.name != "final_answer")
    assert final.output_schema is None
    assert final.tool_requirement == ToolRequirement.no_tool()
    assert "reserved for the final response" in final.messages[-1].text


async def test_compaction_uses_the_same_budget_and_releases_the_estimate_before_answering():
    summary = [ModelChunk(text="Summary", usage=ModelUsage(1_200, 200))]
    model = ScriptedModel(["First", "Retained", summary, "Answer"])
    context = Context(compaction=Compaction(trigger=every_turns(1), keep_last_steps=1))
    agent = Agent(model=model, limits=Limits(token_budget=4_000), context=context)
    async with agent.session() as session:
        await session.run("x" * 4_000)
        await session.run("Retain")
        answer = await session.run("Answer")
        assert answer.completed
        assert session.token_budget == TokenBudget(4_000, 1_400, 0)
    assert 0 < model.requests[2].settings.max_tokens < 3_000
    assert 0 < model.requests[3].settings.max_tokens < 2_600


async def test_compaction_skips_an_unaffordable_summary_without_losing_history():
    model = ScriptedModel(["First", "Retained"])
    context = Context(compaction=Compaction(trigger=every_turns(1), keep_last_steps=1))
    agent = Agent(model=model, limits=Limits(token_budget=4_000), context=context)
    async with agent.session() as session:
        await session.run("x" * 4_000)
        await session.run("Retain")
        answer = await session.run("Answer", token_budget=100)
        assert answer.stop_reason is StopReason.TOKEN_BUDGET
        assert "First" in [m.text for m in session.messages]
    assert len(model.requests) == 2


async def test_nested_delegation_charges_the_root_once_and_preserves_its_summary():
    leaf_model = ScriptedModel([progress(55_000)])
    leaf = Agent(model=leaf_model, plugins=[Research()])
    middle_model = ScriptedModel([[delegation("leaf"), ModelChunk(usage=ModelUsage(0, 20_000))]])
    middle = Agent(
        model=middle_model,
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[Subagents({"leaf": leaf}, max_depth=2, max_parallel=1)],
    )
    root = ScriptedModel(
        [[delegation("review"), ModelChunk(usage=ModelUsage(0, 20_000))], "Partial findings"]
    )
    agent = Agent(
        model=root,
        limits=Limits(token_budget=100_000),
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[BudgetHints(), Subagents({"review": middle}, max_depth=2, max_parallel=1)],
    )
    async with agent.session() as session:
        result = await session.run("Check")
        assert session.tree_usage.total_tokens == 95_000
        assert session.token_budget == TokenBudget(100_000, 95_000, 0)
        assert session.usage.total_tokens == 20_000
    assert result.stop_reason is StopReason.TOKEN_BUDGET
    assert result.text == "Partial findings"
    assert len(leaf_model.requests) == len(middle_model.requests) == 1
    assert root.requests[-1].tools == root.requests[0].tools
    assert root.requests[-1].tool_requirement == ToolRequirement.no_tool()
    assert root.requests[-1].settings.max_tokens < 5_000


async def test_siblings_reserve_from_one_pool_and_release_unused_tokens():
    started = asyncio.Event()
    finish = asyncio.Event()
    caps = []

    async def work(request):
        caps.append(request.settings.max_tokens)
        if len(caps) == 2:
            started.set()
        await finish.wait()
        yield ModelChunk(text="Done", usage=ModelUsage(100, 100))

    model = ScriptedModel([[delegation("review"), delegation("review")], "Finished"])
    agent = Agent(
        model=model,
        limits=Limits(token_budget=20_000),
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[Subagents({"review": Agent(model=CallbackModel(work))}, max_parallel=2)],
    )
    async with asyncio.timeout(_TEST_TIMEOUT_SECONDS), agent.session() as session:
        handle = await session.submit("Check both")
        await started.wait()
        snapshot = session.token_budget
        assert sum(caps) < snapshot.reserved <= 20_000
        assert snapshot.remaining == 20_000 - snapshot.reserved
        finish.set()
        result = await handle.result()
        assert result.completed
        assert session.token_budget == TokenBudget(20_000, 400, 0)


async def test_sibling_waits_for_a_large_reservation_then_rechecks_actual_usage():
    caps = []

    async def work(request):
        caps.append(request.settings.max_tokens)
        yield ModelChunk(text="Done", usage=ModelUsage(0, 500))

    child_model = CallbackModel(work, settings=GenerationSettings(max_tokens=30_000))
    model = ScriptedModel([[delegation("review"), delegation("review")], "Finished"])
    agent = Agent(
        model=model,
        limits=Limits(token_budget=20_000),
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[Subagents({"review": Agent(model=child_model)}, max_parallel=2)],
    )
    async with asyncio.timeout(_TEST_TIMEOUT_SECONDS), agent.session() as session:
        result = await session.run("Check both")
        assert result.completed
        assert len(caps) == 2 and caps[0] - caps[1] == 500
        assert session.token_budget == TokenBudget(20_000, 1_000, 0)


async def test_background_result_resumes_the_original_allowance_after_an_idle_period():
    release = asyncio.Event()
    notified = asyncio.Event()
    caps = []

    async def work(request):
        await release.wait()
        yield ModelChunk(text="Finished", usage=ModelUsage(0, 1_000))

    async def coordinate(request):
        caps.append(request.settings.max_tokens)
        if len(caps) == 1:
            call = ToolCall("spawn", {"agent": "review", "task": "Review"})
            yield ModelChunk(tool_call=call, usage=ModelUsage(0, 1_000))
        else:
            if len(caps) == 3:
                notified.set()
            yield ModelChunk(text="Acknowledged", usage=ModelUsage(0, 100))

    agent = Agent(
        model=CallbackModel(coordinate),
        limits=Limits(token_budget=50_000),
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[Subagents({"review": Agent(model=CallbackModel(work))})],
    )
    async with asyncio.timeout(_TEST_TIMEOUT_SECONDS), agent.session() as session:
        first = await session.run("Review", token_budget=20_000)
        assert first.completed
        release.set()
        await notified.wait()
        await session.wait_until_idle()
        assert 0 < caps[-1] < 17_900
        assert session.token_budget == TokenBudget(20_000, 2_200, 0)
        wakeup = session.last(TurnStartedEvent)
        assert wakeup.limits.token_budget == 20_000 and wakeup.prior_tokens == 2_100


async def test_timeout_releases_reservations_and_allows_the_next_turn():
    slow = True

    async def respond(request):
        if slow:
            await asyncio.Event().wait()
        yield ModelChunk(text="Done")

    timeout_seconds = 0.1
    limits = Limits(token_budget=1_000, timeout_seconds=timeout_seconds)
    agent = Agent(model=CallbackModel(respond), limits=limits)
    async with asyncio.timeout(_TEST_TIMEOUT_SECONDS), agent.session() as session:
        result = await session.run("Slow")
        assert result.stop_reason is StopReason.TIMEOUT
        assert session.token_budget == TokenBudget(1_000, 0, 0)
        slow = False
        second = await session.run("Fast")
        assert second.completed
