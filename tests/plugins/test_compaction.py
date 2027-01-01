import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace

import pytest

from harnessed import (
    Agent,
    Compaction,
    Context,
    Limits,
    Plugin,
    ServerSideCompaction,
    hook,
    tool,
)
from harnessed.context import ContextState, Summary, at_ratio, every_turns
from harnessed.errors import ConfigError, ContextLengthExceeded, SessionStateError
from harnessed.events import (
    CompactionAppliedEvent,
    CompactionStartedEvent,
    ModelRequestedEvent,
    ModelUsageRecordedEvent,
    TurnEndedEvent,
    TurnOutcome,
)
from harnessed.hooks import PrepareRequest
from harnessed.models import (
    AssistantMessage,
    Model,
    ModelChunk,
    ModelInfo,
    ModelRequest,
    ModelResponse,
    ModelUsage,
    SystemMessage,
    ToolCall,
    UsagePurpose,
)
from harnessed.sessions.control import SessionStatus
from harnessed.testing import CallbackModel, ScriptedModel, reply
from tests._audit import Audit, AuditProjection, roundtrip
from tests._coordination import release_on_exit


class Brief:
    def __init__(self):
        self.sources = []

    async def summarize(self, request):
        messages = request.context.history_to_compact
        self.sources.append(messages)
        return Summary(f"summary {len(self.sources)}")


@pytest.mark.parametrize("threshold", [0, -1, True, 0.5])
def test_server_threshold_requires_a_positive_integer(threshold):
    with pytest.raises(ValueError, match="threshold_tokens"):
        ServerSideCompaction(threshold_tokens=threshold)


def test_server_side_compaction_only_accepts_a_local_fallback():
    policy = ServerSideCompaction(threshold_tokens=8000)
    assert policy.fallback is None
    with pytest.raises(ValueError, match="fallback"):
        ServerSideCompaction(threshold_tokens=8000, fallback=policy)


async def test_server_compaction_falls_back_to_summary_on_an_ordinary_model():
    summarizer = Brief()
    model = ScriptedModel(["one", "two", "three"])
    policy = ServerSideCompaction(
        threshold_tokens=8000,
        fallback=Compaction(trigger=every_turns(2), keep_last_steps=1, summarizer=summarizer),
    )
    async with Agent(model=model, context=Context(compaction=policy)).session() as session:
        await session.run("old " * 500)
        await session.run("keep")
        await session.run("continue")

    assert len(summarizer.sources) == 1
    request = model.requests[-1]
    assert request.settings.provider_options == {}
    assert "Conversation summary:\nsummary 1" in [message.text for message in request.messages]
    assert request.messages[-1].text == "continue"


class WindowModel(CallbackModel):
    supports_server_compaction = True

    def prepare_server_compaction(
        self, request: ModelRequest, *, threshold_tokens: int
    ) -> ModelRequest:
        assert threshold_tokens == 8000
        return replace(request, messages=request.messages[-2:])


async def test_required_server_compaction_checks_replacement_before_transport():
    async def chunks(request):
        yield ModelChunk(text="ok")

    replacement = ScriptedModel([])
    context = Context(compaction=ServerSideCompaction(threshold_tokens=8000))
    async with Agent(model=WindowModel(chunks), context=context).session() as session:
        await session.run("start")
        session.scope.provide(Model, replacement)
        with pytest.raises(ConfigError, match=r"ServerSideCompaction.*scripted"):
            await session.run("continue")
    assert replacement.requests == []


async def test_server_overflow_summarizes_the_original_history_behind_the_replay_window():
    async def chunks(request):
        if len(model.requests) == 3:
            raise ContextLengthExceeded("Window exceeded")
        yield ModelChunk(text="ok")

    model = WindowModel(chunks)
    brief = Brief()
    policy = ServerSideCompaction(
        threshold_tokens=8000, fallback=Compaction(summarizer=brief, keep_last_steps=1)
    )
    async with Agent(model=model, context=Context(compaction=policy)).session() as session:
        await session.run("original " * 500)
        await session.run("keep")
        result = await session.run("continue")

    assert result.text == "ok" and len(model.requests) == 4
    assert [message.text for message in brief.sources[0]] == ["original " * 500, "ok"]


@pytest.mark.parametrize("context_window", [None, 2000])
async def test_compaction_window_uses_captured_model(context_window: int | None) -> None:
    original = ScriptedModel(["original"], info=ModelInfo("original", context_window=8000))
    replacement = ScriptedModel([], info=ModelInfo("replacement", context_window=64))
    windows: list[int | None] = []

    async def swap(
        event: PrepareRequest, next_: Callable[[], Awaitable[ModelRequest]]
    ) -> ModelRequest:
        session.scope.provide(Model, replacement)
        return await next_()

    async with Agent(
        model=original,
        context=Context(
            max_tokens=context_window,
            compaction=Compaction(
                trigger=lambda state: windows.append(state.context_window) or False
            ),
        ),
    ).session() as session:
        session.scope.on(PrepareRequest, swap)
        assert (await session.run("hello")).text == "original"
        assert windows == [context_window or original.info.context_window]
        assert replacement.requests == []


async def test_default_summary_uses_captured_model_after_a_request_hook() -> None:
    original = ScriptedModel(
        ["first", "retained", "summary", "second"], info=ModelInfo("original", max_output=2048)
    )
    replacement = ScriptedModel([], info=ModelInfo("replacement"))

    async def swap(
        event: PrepareRequest, next_: Callable[[], Awaitable[ModelRequest]]
    ) -> ModelRequest:
        session.scope.provide(Model, replacement)
        return await next_()

    async with Agent(
        model=original,
        context=Context(compaction=Compaction(trigger=every_turns(1), keep_last_steps=1)),
    ).session() as session:
        await session.run("x" * 4000)
        await session.run("retained")
        session.scope.on(PrepareRequest, swap)
        assert (await session.run("current")).text == "second"
        assert session.last(CompactionAppliedEvent).summary == "summary"
        assert len(original.requests) == 4
        assert replacement.requests == []


async def test_manual_summary_uses_captured_model_before_start_observers() -> None:
    original = ScriptedModel(
        ["first", "retained", "summary"], info=ModelInfo("original", max_output=2048)
    )
    replacement = ScriptedModel([], info=ModelInfo("replacement"))
    async with Agent(
        model=original,
        context=Context(compaction=Compaction(trigger=lambda state: False, keep_last_steps=1)),
    ).session() as session:
        await session.run("x" * 4000)
        await session.run("retained")

        def swap(event: CompactionStartedEvent) -> None:
            session.scope.provide(Model, replacement)

        session.scope.on(CompactionStartedEvent, swap)
        applied = await session.compact()
        assert applied is not None and applied.summary == "summary"
        assert len(original.requests) == 3
        assert replacement.requests == []


async def test_context_recovery_summary_uses_captured_model() -> None:
    requests: list[ModelRequest] = []

    async def chunks(request: ModelRequest) -> AsyncIterator[ModelChunk]:
        requests.append(request)
        if len(requests) == 3:
            raise ContextLengthExceeded("Too large")
        yield ModelChunk(text="first" if len(requests) == 1 else "summary")

    original = CallbackModel(chunks, info=ModelInfo("original", max_output=2048))
    replacement = ScriptedModel(["continued"], info=ModelInfo("replacement"))

    async def swap(
        event: PrepareRequest, next_: Callable[[], Awaitable[ModelRequest]]
    ) -> ModelRequest:
        session.scope.provide(Model, replacement)
        return await next_()

    async with Agent(
        model=original,
        context=Context(compaction=Compaction(trigger=lambda state: False, keep_last_steps=1)),
    ).session() as session:
        await session.run("x" * 4000)
        await session.run("retained")
        session.scope.on(PrepareRequest, swap)
        assert (await session.run("current")).text == "continued"
        assert session.last(CompactionAppliedEvent).summary == "summary"
        assert len(original.requests) == 4
        assert len(replacement.requests) == 1
        assert session.last(ModelRequestedEvent).model == replacement.info


async def test_default_summarizer_uses_the_session_model_and_preserves_fixed_instructions():
    model = ScriptedModel(["first", "retained", "summary", "second"])
    async with Agent(
        model=model,
        instructions="Fixed instructions.",
        context=Context(
            compaction=Compaction(trigger=every_turns(1), keep_last_steps=1, prompt="Keep paths.")
        ),
    ).session() as session:
        session_audit = Audit(session)
        await session.run("x" * 4000)
        await session.run("retained")
        await session.run("current")
        summary_request = model.requests[2]
        assert summary_request.tools == model.requests[1].tools
        assert [message.text for message in summary_request.messages[:-1]] == [
            "Fixed instructions.",
            "x" * 4000,
            "first",
        ]
        assert summary_request.messages[-1].text.startswith("Keep paths.")
        assert summary_request.settings == model.requests[1].settings
        assert [message.text for message in model.requests[3].messages] == [
            "Fixed instructions.",
            "Conversation summary:\nsummary",
            "retained",
            "retained",
            "current",
        ]
        assert await session.prompt.render() == "Fixed instructions."
        applied = session.last(CompactionAppliedEvent)
        assert applied.before_tokens > applied.after_tokens
        records = [roundtrip(event) for event in session_audit.events]
        assert AuditProjection(records).messages == session.messages


@pytest.mark.parametrize("reduces_context", [True, False])
async def test_compaction_usage_is_counted_and_replayed_even_when_no_summary_is_applied(
    reduces_context,
):
    summary = "summary" if reduces_context else "y" * 8000
    model = ScriptedModel(
        [
            reply("first", usage=ModelUsage(28, 4)),
            "retained",
            reply(summary, usage=ModelUsage(123, 12)),
            reply("next", usage=ModelUsage(7, 3)),
        ]
    )
    async with Agent(
        model=model,
        context=Context(compaction=Compaction(trigger=every_turns(1), keep_last_steps=1)),
    ).session() as session:
        session_audit = Audit(session)
        await session.run("x" * 4000)
        await session.run("retained")
        result = await session.run("current")
        assert session.usage.input_tokens == 158 and session.usage.output_tokens == 19
        assert session.last(TurnEndedEvent).usage == result.usage == ModelUsage(130, 15)
        summaries = [
            event
            for event in session_audit.events
            if isinstance(event, ModelUsageRecordedEvent)
            and event.purpose is UsagePurpose.COMPACTION
        ]
        assert len(summaries) == 1 and summaries[0].usage == ModelUsage(123, 12)
        assert summaries[0].model == model.info
        records = [roundtrip(event) for event in session_audit.events]
        assert AuditProjection(records).usage == session.usage
        assert (session.last(CompactionAppliedEvent) is not None) == reduces_context


@pytest.mark.parametrize(
    "message", [AssistantMessage("  "), AssistantMessage(tool_calls=(ToolCall("work"),))]
)
async def test_invalid_summarizer_responses_still_contribute_their_usage(message):
    model = ScriptedModel(
        [
            reply("first", usage=ModelUsage(28, 4)),
            "retained",
            ModelResponse(message, ModelUsage(100, 10)),
            ModelResponse(AssistantMessage("  "), ModelUsage(23, 2)),
        ]
    )
    async with Agent(
        model=model,
        context=Context(compaction=Compaction(trigger=every_turns(1), keep_last_steps=1)),
    ).session() as session:
        session_audit = Audit(session)
        await session.run("x" * 4000)
        await session.run("retained")
        with pytest.raises(ValueError, match="Summarizer returned"):
            await session.run("current")
        asked_again = 23 if message.tool_calls else 0
        assert session.usage.input_tokens == 128 + asked_again
        recorded = session.last(ModelUsageRecordedEvent)
        assert recorded.purpose is UsagePurpose.COMPACTION and recorded.model == model.info
        records = [roundtrip(event) for event in session_audit.events]
        assert AuditProjection(records).usage == session.usage


async def test_periodic_trigger_counts_new_closed_turns_and_reuses_the_previous_summary():
    brief = Brief()
    model = ScriptedModel(["answer"] * 6)
    async with Agent(
        model=model,
        context=Context(
            compaction=Compaction(trigger=every_turns(2), summarizer=brief, keep_last_steps=1)
        ),
    ).session() as session:
        session_audit = Audit(session)
        counts = []
        for index in range(6):
            await session.run(f"task {index}: " + "x" * 500)
            counts.append(
                sum(isinstance(event, CompactionAppliedEvent) for event in session_audit.events)
            )
        assert counts == [0, 0, 1, 1, 2, 2]
        assert "Conversation summary:\nsummary 1" in [message.text for message in brief.sources[1]]


async def test_compaction_runs_after_request_hooks_and_preserves_their_extra_context():
    class Scope(Plugin):
        @hook(PrepareRequest)
        async def add(self, event, next_):
            request = await next_()
            return replace(request, messages=(*request.messages, SystemMessage("HOOK CONTEXT")))

    brief = Brief()
    model = ScriptedModel(["first", "retained", "second"])
    async with Agent(
        model=model,
        plugins=[Scope()],
        context=Context(
            compaction=Compaction(trigger=every_turns(1), summarizer=brief, keep_last_steps=1)
        ),
    ).session() as session:
        await session.run("x" * 4000)
        await session.run("retained")
        await session.run("current")
        assert len(brief.sources) == 1
        assert model.requests[-1].messages[-1].text == "HOOK CONTEXT"
        assert "HOOK CONTEXT" not in [message.text for message in brief.sources[0]]


async def test_budget_overflow_forces_compaction_even_when_the_trigger_is_not_due():
    brief = Brief()
    model = ScriptedModel(["first", "retained", "second"])
    async with Agent(
        model=model,
        context=Context(
            max_tokens=720,
            compaction=Compaction(trigger=lambda state: False, summarizer=brief, keep_last_steps=1),
        ),
    ).session() as session:
        await session.run("x" * 1000)
        await session.run("retained")
        await session.run("y" * 1000)
        assert session.last(CompactionAppliedEvent) is not None and len(brief.sources) == 1
        assert not any(message.text == "x" * 1000 for message in model.requests[-1].messages)


async def test_manual_compaction_works_without_the_policy_plugin_and_does_not_change_pause():
    model = ScriptedModel(["first", "second", "third", "manual summary"])
    async with Agent(model=model).session() as session:
        session_audit = Audit(session)
        assert await session.compact() is None and model.requests == []
        for index in range(3):
            await session.run(f"task {index}: " + "x" * 1000)
        original = session_audit.events
        await session.pause()
        applied = await session.compact()
        assert applied is not None and applied.policy == "manual"
        assert session_audit.events[: len(original)] == original
        assert session.status is SessionStatus.PAUSED
        assert session.messages[0].text == "Conversation summary:\nmanual summary"
        assert any(message.text.startswith("task 1:") for message in session.messages)
        assert any(message.text.startswith("task 2:") for message in session.messages)
        assert await session.compact() is None


async def test_running_compaction_requires_an_explicit_pause():
    started = asyncio.Event()

    async def chunks(request):
        started.set()
        await asyncio.Event().wait()
        yield ModelChunk(text="never")

    async with Agent(model=CallbackModel(chunks)).session() as session:
        running = asyncio.create_task(session.run("task"))
        await asyncio.wait_for(started.wait(), 3)
        with pytest.raises(SessionStateError, match="Pause the session"):
            await session.compact()
        await session.abort()
        await asyncio.wait_for(running, timeout=5)


@pytest.mark.parametrize(
    ("operation", "summarized", "closed"), [("run", True, False), ("close", False, True)]
)
async def test_new_model_calls_and_close_wait_for_manual_compaction(operation, summarized, closed):
    started, release = asyncio.Event(), asyncio.Event()

    class Blocked:
        async def summarize(self, request):
            started.set()
            await release.wait()
            return Summary("short summary")

    model = ScriptedModel(["first", "second", "third", "next"])
    async with Agent(
        model=model,
        context=Context(compaction=Compaction(trigger=lambda state: False, summarizer=Blocked())),
    ).session() as session:
        for index in range(3):
            await session.run(f"task {index}: " + "x" * 1000)
        compacting = asyncio.create_task(session.compact())
        await asyncio.wait_for(started.wait(), 3)
        following = asyncio.create_task(
            session.run("next") if operation == "run" else session.aclose()
        )
        with release_on_exit(release):
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            assert not following.done() and len(model.requests) == 3
        assert await asyncio.wait_for(compacting, 3) is not None
        await asyncio.wait_for(following, 3)
        summaries = [
            message.text.startswith("Conversation summary:")
            for message in model.requests[-1].messages
        ]
        assert any(summaries) is summarized
        assert (session.status is SessionStatus.CLOSED) is closed


async def test_ratio_requires_known_metadata_or_a_loop_override():
    model = ScriptedModel(["answer"], info=ModelInfo("unknown"))
    with pytest.raises(ConfigError, match="context window"):
        await Agent(model=model, context=Context(compaction=Compaction())).run("task")
    assert not model.requests
    result = await Agent(
        model=model, context=Context(max_tokens=2000, compaction=Compaction())
    ).run("task")
    assert result.text == "answer"


@pytest.mark.parametrize(
    "create",
    [
        lambda: at_ratio(0),
        lambda: at_ratio(True),
        lambda: at_ratio(float("nan")),
        lambda: every_turns(True),
        lambda: every_turns(0),
        lambda: Compaction(keep_last_steps=-1),
        lambda: Compaction(keep_last_steps=True),
        lambda: Compaction(max_summary_tokens=0),
        lambda: Compaction(target_tokens=0),
        lambda: Compaction(target_ratio=0),
        lambda: Compaction(target_ratio=0.5, target_tokens=10),
        lambda: Compaction(prompt=3),
    ],
)
def test_options_and_triggers_validate_at_configuration(create):
    with pytest.raises(ValueError):
        create()


def test_unknown_constructor_options_fail_at_the_python_signature():
    with pytest.raises(TypeError, match="unexpected keyword"):
        Compaction(unknown=1)


async def test_async_triggers_and_non_boolean_trigger_results_are_rejected():
    async def trigger(state):
        return True

    with pytest.raises(ValueError, match="synchronous"):
        Compaction(trigger=trigger)
    with pytest.raises(ValueError):
        await Agent(
            model=ScriptedModel([]), context=Context(compaction=Compaction(trigger=lambda state: 1))
        ).run("task")
    with pytest.raises(TypeError, match="synchronous boolean"):
        await Agent(
            model=ScriptedModel([]),
            context=Context(compaction=Compaction(trigger=lambda state: trigger(state))),
        ).run("task")


def test_trigger_state_includes_reserved_output_and_new_turn_count():
    state = ContextState(600, 200, 1000, 5)
    assert state.ratio == 0.8 and at_ratio(0.8)(state) and every_turns(5)(state)
    assert not at_ratio(0.9)(state) and not every_turns(6)(state)


async def test_provider_context_error_compacts_once_then_retries_as_a_new_step():
    effects = []
    started = asyncio.Event()
    model = None

    class Work(Plugin):
        @tool(readonly=True, parallel=True)
        async def work(self) -> str:
            effects.append("work")
            started.set()
            return "ready"

    async def chunks(request):
        assert model is not None
        number = len(model.requests)
        if number == 3:
            yield ModelChunk(tool_call=ToolCall("work"))
            async with asyncio.timeout(5):
                await started.wait()
            raise ContextLengthExceeded("Provider window was exceeded")
        if number == 4:
            yield ModelChunk(tool_call=ToolCall("work"))
        else:
            yield ModelChunk(text=f"answer {number}")

    model = CallbackModel(chunks)
    brief = Brief()
    async with Agent(
        model=model,
        plugins=[Work()],
        context=Context(
            compaction=Compaction(trigger=lambda state: False, summarizer=brief, keep_last_steps=1)
        ),
    ).session() as session:
        session_audit = Audit(session)
        await session.run("x" * 4000)
        await session.run("retained")
        result = await session.run("current")
        assert result.text == "answer 5" and effects == ["work", "work"]
        assert len(brief.sources) == 1 and len(result.tool_calls) == 1
        assert [step.reason for step in session_audit.turns[-1].steps] == [
            "context_limit",
            "completed",
            "completed",
        ]
        assert all(
            sum(isinstance(event, ModelRequestedEvent) for event in step.events) == 1
            for step in session_audit.turns[-1].steps
        )
        assert not any(message.text == "x" * 4000 for message in model.requests[3].messages)
        restored = [roundtrip(event) for event in session_audit.events]
        assert AuditProjection(restored).turns == session_audit.turns


@pytest.mark.parametrize("case", ["no-policy", "no-history", "partial", "step-limit", "repeated"])
async def test_context_retry_is_bounded_and_requires_a_safe_smaller_request(case):
    model = None

    async def chunks(request):
        assert model is not None
        if len(model.requests) <= 2 and case != "no-history":
            yield ModelChunk(text="first")
            return
        if case == "partial":
            yield ModelChunk(text="visible prefix")
        raise ContextLengthExceeded("Still too large")

    model = CallbackModel(chunks)
    brief = Brief()
    compaction = (
        None
        if case == "no-policy"
        else Compaction(trigger=lambda state: False, summarizer=brief, keep_last_steps=1)
    )
    plugins = [Limits(max_steps=1)] if case == "step-limit" else []
    async with Agent(
        model=model, context=Context(compaction=compaction), plugins=plugins
    ).session() as session:
        session_audit = Audit(session)
        if case != "no-history":
            await session.run("x" * 4000)
            await session.run("retained")
        with pytest.raises(ContextLengthExceeded, match="Still too large"):
            await session.run("current")
        assert session_audit.turns[-1].reason == TurnOutcome.ABORTED
        assert len(brief.sources) == (1 if case == "repeated" else 0)
        assert len(model.requests) == (
            1 if case == "no-history" else 4 if case == "repeated" else 3
        )
