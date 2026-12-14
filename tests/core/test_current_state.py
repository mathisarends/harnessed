from dataclasses import replace

import pytest
from pydantic import ValidationError

from harnessed import (
    Agent,
    CurrentState,
    Harness,
    Plugin,
    ReActLoop,
    SystemPrompt,
    TokenEstimates,
    hook,
    tool,
)
from harnessed.errors import ContextBudgetExceeded
from harnessed.events import Observation
from harnessed.hooks import Next, PrepareRequest, PreStep, StepDecision
from harnessed.models import (
    AssistantMessage,
    ImagePart,
    ModelRequest,
    ModelResponse,
    SystemMessage,
    TextPart,
    ToolCall,
    ToolMessage,
    UserMessage,
)
from harnessed.testing import ScriptedModel, call


class Screen(Plugin):
    @hook(PreStep)
    async def observe(self, event: PreStep, next_: Next[StepDecision]) -> StepDecision:
        page = UserMessage(
            (TextPart(f"page {event.step}"), ImagePart(f"https://example.org/{event.step}.png"))
        )
        event.session.observe(page, source="browser", refs=(f"frame-{event.step}",))
        return await next_()

    @tool(readonly=True)
    def read(self, label: str) -> str:
        """Read a field from the current page."""
        return f"read {label}"


async def test_current_state_keeps_inputs_and_only_fresh_observations() -> None:
    model = ScriptedModel([call(Screen.read, label="time"), "done", "next"])
    agent = Agent(
        model=model, instructions="Inspect the page.", context=CurrentState(), plugins=[Screen()]
    )

    async def add_instruction(event: PrepareRequest, next_: Next[ModelRequest]) -> ModelRequest:
        if event.step == 1:
            await event.session.inbox.steer("Only direct trains")
        return await next_()

    async with agent.session() as session:
        session.observe(UserMessage("A dialog opened"), source="hint")
        remove = session.scope.on(PrepareRequest, add_instruction)
        result = await session.run("Find a train")
        await remove()
        receipts = [
            e.observations for e in result.events if isinstance(e, Observation.IncludedEvent)
        ]
        assert [item.source for item in receipts[0]] == ["hint", "browser"]
        assert [item.refs for item in receipts[1]] == [("frame-2",)]
        assert [m.text for m in model.requests[1].messages] == [
            "Inspect the page.",
            "Find a train",
            "Only direct trains",
            "page 2",
        ]
        assert model.requests[1].messages[-1].content == (
            TextPart("page 2"),
            ImagePart("https://example.org/2.png"),
        )
        assert await session.compact() is None
        assert "A dialog opened" in [m.text for m in session.messages]
        assert "read time" in [m.text for m in session.messages]
        await session.run("Another task")
    assert [m.text for m in model.requests[-1].messages] == [
        "Inspect the page.",
        "Another task",
        "page 1",
    ]


async def test_past_steps_keep_parallel_calls_with_their_results_in_this_turn() -> None:
    calls = (ToolCall("read", {"label": "time"}), ToolCall("read", {"label": "price"}))
    batch = ModelResponse(AssistantMessage(tool_calls=calls))
    model = ScriptedModel(["previous answer", call(Screen.read, label="date"), batch, "done"])
    harness = Harness(
        model,
        TokenEstimates(),
        CurrentState(past_steps=1),
        SystemPrompt("Read fields."),
        Screen(),
        ReActLoop(),
    )
    async with harness.session() as session:
        await session.run("Previous task")
        await session.run("Find a train")

    assert [m.text for m in model.requests[1].messages] == [
        "Read fields.",
        "Find a train",
        "page 1",
    ]
    messages = model.requests[-1].messages
    assert [m.text for m in messages] == [
        "Read fields.",
        "Find a train",
        "",
        "read time",
        "read price",
        "page 3",
    ]
    assert messages[2].tool_calls == calls
    assert [m.tool_call_id for m in messages if isinstance(m, ToolMessage)] == [c.id for c in calls]


async def test_an_identical_snapshot_in_another_turn_only_acknowledges_the_new_capture() -> None:
    model = ScriptedModel(["one", "two"])
    async with Agent(model=model, context=CurrentState()).session() as session:
        page = UserMessage("same page", id="snapshot")
        session.observe(page, source="browser", refs=("first",))
        await session.run("Inspect")
        session.observe(page, source="browser", refs=("second",))
        result = await session.run("Inspect again")
    receipt = next(e for e in result.events if isinstance(e, Observation.IncludedEvent))
    assert [item.refs for item in receipt.observations] == [("second",)]
    assert [m.text for m in model.requests[-1].messages] == ["Inspect again", "same page"]


async def test_three_past_steps_slide_forward_without_replaying_old_pages() -> None:
    labels = ("date", "time", "price", "platform")
    responses = [call(Screen.read, label=label) for label in labels]
    model = ScriptedModel([*responses, "done"])
    agent = Agent(model=model, context=CurrentState(past_steps=3), plugins=[Screen()])
    await agent.run("Find a train")

    messages = model.requests[-1].messages
    assert [m.text for m in messages if isinstance(m, UserMessage)] == ["Find a train", "page 5"]
    assert [m.text for m in messages if isinstance(m, ToolMessage)] == [
        "read time",
        "read price",
        "read platform",
    ]


async def test_current_state_preserves_request_hook_edits_and_budgets_the_result() -> None:
    async def edit(_event: PrepareRequest, next_: Next[ModelRequest]) -> ModelRequest:
        request = await next_()
        goal = replace(request.messages[-1], content="redacted")
        messages = (*request.messages[:-1], goal, SystemMessage("one request only"))
        return replace(request, messages=messages)

    model = ScriptedModel(["answer"])
    context = CurrentState(max_tokens=512, reserve_tokens=32)
    harness = Harness(model, TokenEstimates(), context, ReActLoop())
    async with harness.session() as session:
        await session.append_message(UserMessage("old " * 2000))
        remove = session.scope.on(PrepareRequest, edit)
        await session.run("private")
        await remove()
        with pytest.raises(ContextBudgetExceeded) as error:
            await session.run("large " * 2000)
    assert error.value.reserve_tokens == 32
    assert len(model.requests) == 1
    assert [m.text for m in model.requests[0].messages] == ["redacted", "one request only"]


@pytest.mark.parametrize("past_steps", [-1, True, 1.5])
def test_past_steps_requires_a_nonnegative_integer(past_steps: object) -> None:
    with pytest.raises(ValidationError, match="past_steps"):
        CurrentState(past_steps=past_steps)  # ty: ignore[invalid-argument-type] -- invalid SDK input
