from collections.abc import AsyncIterator
from dataclasses import replace

import pytest
from pydantic import BaseModel

from harnessed import (
    Agent,
    Approvals,
    Compaction,
    Context,
    Decision,
    Plugin,
    ServerSideCompaction,
    tool,
)
from harnessed.context import every_turns
from harnessed.errors import ContextLengthExceeded, ProviderUnavailable
from harnessed.events import CompactionAppliedEvent
from harnessed.models import (
    AssistantMessage,
    InputOrigin,
    Model,
    ModelChunk,
    ModelRequest,
    ModelResponse,
    ModelUsage,
    ProviderState,
    SystemMessage,
    ToolCall,
    ToolRequirementMode,
    UserMessage,
)
from harnessed.plugins import Subagents
from harnessed.sessions import HistoryEntry, SessionState
from harnessed.testing import CallbackModel, ScriptedModel, call
from tests._commits import CommitRecorder


class Notes(Plugin):
    @tool(readonly=True, description="Read a long note.")
    def read_note(self) -> str:
        return "detail " * 400


class Answer(BaseModel):
    text: str


def _agent(model: Model, compaction: Compaction | None = None, **options) -> Agent:
    if compaction is None:
        compaction = Compaction(trigger=every_turns(1), keep_last_steps=1)
    return Agent(model=model, context=Context(compaction=compaction), **options)


def _texts(request: ModelRequest) -> list[str]:
    return [message.text for message in request.messages]


async def test_the_model_writes_the_handoff_as_the_next_message_of_its_own_conversation():
    model = ScriptedModel([call("read_note"), "found it", "noted", "handoff"])
    compaction = Compaction(trigger=lambda _: False, keep_last_steps=1)
    agent = _agent(model, compaction, plugins=[Notes()], instructions="Be brief.")
    async with agent.session() as session:
        await session.run("Find the cause.")
        await session.run("Remember it.")
        assert await session.compact() is not None
    asked = model.requests[3]
    answered = model.requests[1]
    assert asked.messages[: len(answered.messages)] == answered.messages
    assert asked.tools == answered.tools
    assert asked.settings.provider_options == answered.settings.provider_options
    assert asked.stable_messages == len(asked.messages) - 1
    assert isinstance(asked.messages[-1], UserMessage)
    assert "Your reply replaces the conversation above" in asked.messages[-1].text
    assert "Remember it." not in _texts(asked)


async def test_a_tool_call_instead_of_a_handoff_is_answered_by_asking_again_without_tools():
    model = ScriptedModel(
        [
            "a " * 2000,
            "b",
            ModelResponse(AssistantMessage(tool_calls=(ToolCall("read_note"),)), ModelUsage(50, 5)),
            ModelResponse(AssistantMessage("handoff"), ModelUsage(60, 6)),
            "done",
        ]
    )
    async with _agent(model, plugins=[Notes()]).session() as session:
        await session.run("first")
        await session.run("second")
        await session.run("third")
        applied = session.last(CompactionAppliedEvent)
        assert applied is not None and applied.summary == "handoff"
        assert session.usage.input_tokens == 110
    first, second = model.requests[2:4]
    assert first.tool_requirement.mode is ToolRequirementMode.AUTO
    assert second.tool_requirement.mode is ToolRequirementMode.NONE
    assert second.messages == first.messages and second.tools == first.tools


async def test_a_handoff_ignores_the_structured_output_of_the_turn():
    model = ScriptedModel(["a " * 2000, "b", "handoff", call("final_answer", text="done")])
    async with _agent(model).session() as session:
        await session.run("first")
        await session.run("second")
        result = await session.run("third", output=Answer)
        assert result.output == Answer(text="done")
    assert model.requests[2].output_schema is None
    assert "final_answer" not in [tool.name for tool in model.requests[2].tools]


async def test_a_conversation_the_provider_rejects_as_too_long_is_summarized_as_text():
    async def respond(request: ModelRequest) -> AsyncIterator[ModelChunk]:
        if "Your reply replaces" in request.messages[-1].text:
            raise ContextLengthExceeded("too long")
        yield ModelChunk("handoff" if "HISTORY TO COMPACT" in request.messages[-1].text else "ok")

    model = CallbackModel(respond)
    compaction = Compaction(
        trigger=every_turns(1), keep_last_steps=1, max_summary_tokens=100, keep_user_tokens=0
    )
    async with _agent(model, compaction).session() as session:
        await session.run("word " * 700)
        await session.run("second " * 200)
        await session.run("third")
        applied = session.last(CompactionAppliedEvent)
    assert applied is not None and applied.summary == "handoff"
    assert any("HISTORY TO COMPACT" in _texts(request)[-1] for request in model.requests)


async def test_other_provider_errors_during_a_handoff_end_the_run():
    async def respond(request: ModelRequest) -> AsyncIterator[ModelChunk]:
        if "Your reply replaces" in request.messages[-1].text:
            raise ProviderUnavailable("offline")
        yield ModelChunk("a " * 2000)

    model = CallbackModel(respond)
    async with _agent(model).session() as session:
        await session.run("first")
        await session.run("second")
        with pytest.raises(ProviderUnavailable, match="offline"):
            await session.run("third")
        assert session.last(CompactionAppliedEvent) is None


async def test_recent_user_messages_stay_verbatim_in_front_of_the_summary():
    store = CommitRecorder()
    model = ScriptedModel(["a " * 2000, "b " * 2000, "c", "d", "handoff", "e"])
    compaction = Compaction(trigger=lambda _: False, keep_last_steps=1)
    async with _agent(model, compaction).session(id="case", store=store) as session:
        await session.run("Use tabs, never spaces.")
        await session.run("pasted " * 2000)
        await session.run(UserMessage("generated input", origin=InputOrigin.APPLICATION))
        await session.run("Now the tests.")
        assert await session.compact() is not None
        live = [message.text for message in session.messages]
        await session.run("Go on.")
    assert live == [
        "Use tabs, never spaces.",
        "Conversation summary:\nhandoff",
        "Now the tests.",
        "d",
    ]
    assert _texts(model.requests[-1]) == [*live, "Go on."]
    async with _agent(ScriptedModel([])).session(id="case", store=store) as session:
        assert [message.text for message in session.messages] == [*live, "Go on.", "e"]


async def test_user_messages_can_be_left_to_the_summary():
    model = ScriptedModel(["a " * 2000, "b", "handoff"])
    compaction = Compaction(trigger=lambda _: False, keep_last_steps=1, keep_user_tokens=0)
    async with _agent(model, compaction).session() as session:
        await session.run("first")
        await session.run("second")
        assert await session.compact() is not None
        assert "first" not in [message.text for message in session.messages]


class CompactingModel(ScriptedModel):
    supports_native_compaction = True

    def __init__(self, responses, *, error: Exception | None = None, **options) -> None:
        super().__init__(responses, **options)
        self.compacted: list[ModelRequest] = []
        self.error = error

    async def compact(self, request: ModelRequest) -> ModelResponse:
        self.compacted.append(request)
        if self.error is not None:
            raise self.error
        state = ProviderState(
            format="test", version=1, provider="test", model="m", data={"item": "opaque"}
        )
        message = AssistantMessage("Only this model can read it.", provider_state=state)
        return ModelResponse(message, ModelUsage(900, 40, reasoning_tokens=10))


async def test_native_compaction_replaces_the_history_with_the_provider_item():
    store = CommitRecorder()
    model = CompactingModel(["a " * 2000, "b", "c"])
    compaction = Compaction(trigger=every_turns(1), keep_last_steps=1, native=True)
    agent = _agent(model, compaction, instructions="Be brief.")
    async with agent.session(id="case", store=store) as session:
        await session.run("first")
        await session.run("second")
        await session.run("third")
        applied = session.last(CompactionAppliedEvent)
        live = session.messages[1:]
        assert session.usage.input_tokens == 900
    assert _texts(model.compacted[0]) == ["Be brief.", "first", "a " * 2000]
    assert applied is not None and applied.provider_state is not None
    assert _texts(model.requests[-1]) == [
        "Be brief.",
        "first",
        "Only this model can read it.",
        "second",
        "b",
        "third",
    ]
    item = model.requests[-1].messages[2]
    assert isinstance(item, AssistantMessage) and item.provider_state == applied.provider_state
    async with agent.session(id="case", store=store) as session:
        assert session.messages == live


@pytest.mark.parametrize("case", ["unsupported", "too long"])
async def test_native_compaction_falls_back_to_a_summary(case):
    responses = ["a " * 2000, "b", "handoff", "c"]
    if case == "unsupported":
        model = ScriptedModel(responses)
    else:
        model = CompactingModel(responses, error=ContextLengthExceeded("too long"))
    compaction = Compaction(trigger=every_turns(1), keep_last_steps=1, native=True)
    async with _agent(model, compaction).session() as session:
        await session.run("first")
        await session.run("second")
        await session.run("third")
        applied = session.last(CompactionAppliedEvent)
    assert applied is not None and applied.summary == "handoff"
    assert applied.provider_state is None


async def test_a_fork_of_a_natively_compacted_conversation_keeps_the_provider_item():
    model = CompactingModel(
        ["a " * 2000, "b", call("delegate", agent="review", task="Check", fork=True), "done"]
    )
    reviewer = ScriptedModel(["checked"])
    compaction = Compaction(trigger=lambda _: False, keep_last_steps=1, native=True)
    parent = _agent(
        model,
        compaction,
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[Subagents({"review": Agent(model=reviewer)})],
    )
    async with parent.session() as session:
        await session.run("first")
        await session.run("second")
        assert await session.compact() is not None
        await session.run("delegate it")
    forked = reviewer.requests[0].messages
    (item,) = [m for m in forked if isinstance(m, AssistantMessage) and m.provider_state]
    assert item.text == "Only this model can read it."


async def test_the_model_chooses_when_to_compact_inside_a_running_turn():
    model = ScriptedModel(
        [
            call("read_note"),
            call("read_note"),
            call("compact_context"),
            "Cause: the cache. Next: clear it.",
            "fixed",
        ]
    )
    compaction = Compaction(trigger=lambda _: False, keep_last_steps=1, tool=True)
    async with _agent(model, compaction, plugins=[Notes()]).session() as session:
        result = await session.run("Fix the bug.")
        assert result.text == "fixed"
        applied = session.last(CompactionAppliedEvent)
        assert applied is not None and applied.freed_tokens > 1000
    final = model.requests[-1]
    assert _texts(final)[:2] == [
        "Fix the bug.",
        "Conversation summary:\nCause: the cache. Next: clear it.",
    ]
    assert [call.name for message in final.messages for call in message.tool_calls] == [
        "compact_context"
    ]
    assert final.tools == model.requests[0].tools


@pytest.mark.parametrize(
    "compaction",
    [None, Compaction(), ServerSideCompaction(threshold_tokens=8000, fallback=Compaction())],
)
async def test_the_model_gets_no_compaction_tool_unless_asked_for(compaction):
    agent = Agent(model=ScriptedModel([]), context=Context(compaction=compaction))
    async with agent.session() as session:
        assert "compact_context" not in session.tools.names


async def test_the_compaction_tool_has_no_effect_without_earlier_steps():
    model = ScriptedModel([call("compact_context"), "done"])
    compaction = Compaction(trigger=lambda _: False, tool=True)
    async with _agent(model, compaction).session() as session:
        result = await session.run("hello")
        assert result.text == "done"
        assert session.last(CompactionAppliedEvent) is None


def test_a_summary_entry_is_a_system_message_or_a_provider_item():
    plain = HistoryEntry(0, AssistantMessage("text"), summary=True)
    with pytest.raises(ValueError, match="provider's compaction"):
        SessionState(history=(plain,))
    system = replace(plain, message=SystemMessage("text"))
    assert SessionState(history=(system,)).history == (system,)
