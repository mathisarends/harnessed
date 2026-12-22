import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace

import pytest

from harnessed import Agent as Application
from harnessed import (
    Approvals,
    Compaction,
    Context,
    Decision,
    Limits,
    Plugin,
    Service,
    Session,
    tool,
)
from harnessed.context import ContextBudget, Summary, at_ratio, every_turns
from harnessed.errors import ContextBudgetExceeded, ContextLengthExceeded
from harnessed.events import (
    AssistantMessageEvent,
    CompactionAppliedEvent,
    ModelRequestedEvent,
    ModelRequestFailedEvent,
    ModelRequestOutcome,
    TurnOutcome,
)
from harnessed.hooks import DeferCompaction, PrepareRequest
from harnessed.models import (
    GenerationSettings,
    Model,
    ModelChunk,
    ModelInfo,
    Role,
    SystemMessage,
    ToolCall,
)
from harnessed.testing import CallbackModel, ExtractiveSummarizer, ScriptedModel
from tests._audit import Audit, AuditProjection, roundtrip


class RecordingCompactor:
    def __init__(self):
        self.sources = []

    async def summarize(self, request):
        messages = request.context.history_to_compact
        self.sources.append(messages)
        return Summary(f"summary {len(self.sources)}")


async def test_sliding_window_preserves_recent_turns_first_turn_and_tool_pairs_verbatim():

    class ToolsPlugin(Plugin):
        @tool
        async def work(self) -> str:
            return "exact result"

    tools = ToolsPlugin(name="work")

    model = ScriptedModel(
        [[ModelChunk(tool_call=ToolCall("work"))], "FIRST ANSWER", "second", "third", "current"]
    )
    summaries = RecordingCompactor()
    async with Application(
        model=model,
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[tools],
        context=Context(
            compaction=Compaction(
                trigger=every_turns(1),
                summarizer=summaries,
                keep_last_steps=2,
                max_summary_tokens=32,
            )
        ),
    ).session() as agent:
        agent_audit = Audit(agent)
        await agent.run("FIRST GOAL " + "a" * 800)
        first_messages = agent.log.messages
        prefix = agent_audit.events
        await agent.run("SECOND " + "b" * 800)
        await agent.run("THIRD " + "c" * 800)
        await agent.run("CURRENT")
        events = agent_audit.events
        applied = [e for e in events if isinstance(e, CompactionAppliedEvent)]
        assert len(applied) == 2 and applied[0].preserve_turns == ()
        assert applied[0].policy == "Compaction"
        assert applied[0].after_tokens < applied[0].before_tokens
        request = model.requests[-1]
        assert all(message not in request.messages for message in first_messages)
        assert any(m.text.startswith("THIRD ") for m in request.messages)
        assert any(m.text.startswith("SECOND ") for m in request.messages)
        assert "CURRENT" in [m.text for m in request.messages]
        assert Role.TOOL not in [m.type for m in request.messages]
        assert any(m.text.startswith("FIRST GOAL") for m in summaries.sources[1])
        replayed = tuple(roundtrip(e) for e in events)
        assert AuditProjection(replayed).messages == agent.log.messages
        assert events[: len(prefix)] == prefix


async def test_periodic_compaction_counts_new_closed_turns_since_last_event():
    summaries = RecordingCompactor()
    model = ScriptedModel(["answer"] * 6)
    async with Application(
        model=model,
        approvals=Approvals(default=Decision.ALLOW),
        context=Context(
            compaction=Compaction(
                trigger=every_turns(2),
                summarizer=summaries,
                keep_last_steps=1,
                max_summary_tokens=32,
            )
        ),
    ).session() as agent:
        agent_audit = Audit(agent)
        counts = []
        for index in range(6):
            await agent.run(f"task {index} " + "x" * 500)
            counts.append(sum(isinstance(e, CompactionAppliedEvent) for e in agent_audit.events))
        assert counts == [0, 0, 1, 1, 2, 2]
        assert "Conversation summary:\nsummary 1" in [m.text for m in summaries.sources[1]]
        assert sum(entry.summary for entry in agent.log.history_entries()) == 1


@pytest.mark.parametrize("manual", [False, True])
async def test_checkpoint_can_defer_only_one_eligible_attempt(manual):
    summaries = RecordingCompactor()
    policy = Compaction(trigger=every_turns(1), summarizer=summaries, keep_last_steps=1)
    model = ScriptedModel(["answer"] * 4)
    async with Application(model=model, context=Context(compaction=policy)).session() as session:
        checkpoints = []

        def checkpoint(event):
            checkpoints.append(event.state)
            return True

        session.scope.on(DeferCompaction, checkpoint)
        for index in range(3):
            await session.run(f"task {index} " + "x" * 500)
        assert len(checkpoints) == 1 and not summaries.sources
        if manual:
            await session.compact()
        else:
            await session.run("continue")
        assert len(checkpoints) == len(summaries.sources) == 1


async def test_retention_can_only_preserve_currently_available_steps():
    summaries = RecordingCompactor()
    model = ScriptedModel(["answer"] * 4)
    policy = Compaction(trigger=every_turns(1), summarizer=summaries, keep_last_steps=1)
    async with Application(model=model, context=Context(compaction=policy)).session() as agent:
        await agent.run("OLDER " + "a" * 400)
        await agent.run("RECENT " + "b" * 800)
        await agent.run("current")
        assert not any(m.text.startswith("OLDER ") for m in model.requests[-1].messages)
        assert any(m.text.startswith("RECENT ") for m in model.requests[-1].messages)
        state = agent.state()
    wider = Compaction(trigger=every_turns(1), summarizer=summaries, keep_last_steps=3)
    async with Application(model=model, context=Context(compaction=wider)).session(
        state=state
    ) as agent:
        await agent.run("next")
        assert not any(m.text.startswith("OLDER ") for m in model.requests[-1].messages)


async def test_compaction_preserves_request_hook_context_and_combines_triggers_once_per_step():
    summaries = RecordingCompactor()
    model = ScriptedModel(["answer", "kept", "answer"])
    ratio, periodic = (at_ratio(0.1), every_turns(1))
    harness = Application(
        model=model,
        approvals=Approvals(default=Decision.ALLOW),
        context=Context(
            max_tokens=2000,
            compaction=Compaction(
                trigger=lambda state: ratio(state) or periodic(state),
                summarizer=summaries,
                keep_last_steps=1,
                max_summary_tokens=32,
            ),
        ),
    )

    async def request_context(event, next_):
        request = await next_()
        return replace(request, messages=(*request.messages, SystemMessage("HOOK CONTEXT")))

    async with harness.session() as agent:
        agent.scope.on(PrepareRequest, request_context)
        agent_audit = Audit(agent)
        await agent.run("x" * 2000)
        await agent.run("kept")
        await agent.run("current")
        assert len(summaries.sources) == 1
        assert sum(isinstance(e, CompactionAppliedEvent) for e in agent_audit.events) == 1
        assert any(m.text == "HOOK CONTEXT" for m in model.requests[-1].messages)


async def test_inbox_arrival_during_summary_does_not_change_the_summary_identity():
    started, release = (asyncio.Event(), asyncio.Event())

    class BlockingCompactor:
        async def summarize(self, request):
            started.set()
            await release.wait()
            return Summary("saved summary")

    model = ScriptedModel(["answer", "kept", "answer", "answer"])
    async with Application(
        model=model,
        approvals=Approvals(default=Decision.ALLOW),
        context=Context(
            compaction=Compaction(
                trigger=every_turns(1), summarizer=BlockingCompactor(), keep_last_steps=1
            )
        ),
    ).session() as agent:
        agent_audit = Audit(agent)
        await agent.run("x" * 2000)
        await agent.run("kept")
        await agent.submit("current")
        await asyncio.wait_for(started.wait(), timeout=5)
        await agent.steer("NEXT STEP CONTEXT")
        release.set()
        await agent.control.join()
        event = next(e for e in agent_audit.events if isinstance(e, CompactionAppliedEvent))
        [summary] = [entry.message for entry in agent.log.history_entries() if entry.summary]
        assert summary.id == f"compaction:{event.id}"
        assert summary in model.requests[-1].messages
        assert any(m.text == "NEXT STEP CONTEXT" for m in model.requests[-1].messages)
        assert not agent.inbox.pending


async def test_budget_guard_blocks_oversized_requests_after_configure_hooks():
    model = ScriptedModel([])
    harness = Application(
        model=model,
        approvals=Approvals(default=Decision.ALLOW),
        context=Context(max_tokens=100, reserve_tokens=20),
    )

    async def inflate(event, next_):
        request = await next_()
        return replace(request, messages=(*request.messages, SystemMessage("x" * 1000)))

    async with harness.session() as agent:
        agent.scope.on(PrepareRequest, inflate)
        agent_audit = Audit(agent)
        with pytest.raises(ContextBudgetExceeded) as error:
            await agent.run("small")
        assert error.value.limit == 100 and error.value.reserve_tokens == 20
        assert model.requests == []
        assert agent_audit.turns[-1].reason == TurnOutcome.ABORTED


async def test_threshold_uses_guard_limit_and_reserved_output_budget():
    summaries = RecordingCompactor()
    model = ScriptedModel(["answer", "kept", "answer"])
    async with Application(
        model=model,
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[Service(ContextBudget, ContextBudget(limit=720, reserve_tokens=200))],
        context=Context(
            compaction=Compaction(
                trigger=at_ratio(0.8),
                summarizer=summaries,
                keep_last_steps=1,
                max_summary_tokens=32,
            )
        ),
    ).session() as agent:
        await agent.run("x" * 1000)
        await agent.run("kept")
        await agent.run("next")
        assert len(summaries.sources) == 1 and len(model.requests) == 3


async def test_current_turn_and_tool_schemas_are_not_silently_discarded_to_fit_budget():
    class LargeSchema(Plugin):
        @tool
        async def example(self) -> str:
            return "ok"

    LargeSchema.example.__doc__ = "x" * 1000
    tools = LargeSchema()
    model = ScriptedModel([])
    async with Application(
        model=model,
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[tools, Service(ContextBudget, ContextBudget(limit=100))],
        context=Context(
            compaction=Compaction(
                trigger=every_turns(1), summarizer=ExtractiveSummarizer(), keep_last_steps=1
            )
        ),
    ).session() as agent:
        agent_audit = Audit(agent)
        with pytest.raises(ContextBudgetExceeded):
            await agent.run("current task")
        assert model.requests == []
        assert not any(isinstance(e, CompactionAppliedEvent) for e in agent_audit.events)
        assert "current task" in [m.text for m in agent.log.messages]


async def test_removed_turn_pins_are_rejected_at_configuration():
    with pytest.raises(TypeError, match="preserve_turns"):
        Compaction(preserve_turns=["unknown"])


async def test_budget_reserve_uses_maximum_and_keeps_the_stricter_window_limit():
    model = ScriptedModel(["ok"])
    for max_tokens in (80, 200):
        model.settings = GenerationSettings(max_tokens=max_tokens)
        app = Application(
            model=model,
            plugins=[Service(ContextBudget, ContextBudget(limit=400, reserve_tokens=20))],
            context=Context(max_tokens=800),
        )
        async with app.session() as session:
            if max_tokens == 80:
                await session.run("hello")
            else:
                with pytest.raises(ContextBudgetExceeded) as error:
                    await session.run("hello")
                assert error.value.reserve_tokens == 200 and error.value.limit == 400
    assert len(model.requests) == 1


@dataclass(frozen=True, slots=True)
class OverflowingSession:
    session: Session
    model: CallbackModel
    summaries: RecordingCompactor
    audit: Audit


@asynccontextmanager
async def overflow_on_third_request(default_steps: int) -> AsyncIterator[OverflowingSession]:
    async def respond(request):
        if len(model.requests) == 3:
            raise ContextLengthExceeded("Provider context exceeded")
        yield ModelChunk(text="old answer " * 100 if len(model.requests) == 1 else "recovered")

    model = CallbackModel(respond)
    summaries = RecordingCompactor()
    async with Application(
        model=model,
        limits=Limits(default_steps=default_steps),
        context=Context(
            compaction=Compaction(
                trigger=lambda state: False, summarizer=summaries, keep_last_steps=1
            )
        ),
    ).session() as session:
        session_audit = Audit(session)
        await session.run("old question " * 100)
        await session.run("retained")
        yield OverflowingSession(session, model, summaries, session_audit)


def assert_each_request_ends_once(overflow: OverflowingSession) -> None:
    events = overflow.audit.events
    requests = [e for e in events if isinstance(e, ModelRequestedEvent)]
    assert len({e.request_id for e in requests}) == len(overflow.model.requests)
    failure = next(e for e in reversed(events) if isinstance(e, ModelRequestFailedEvent))
    assert failure.request_id == requests[2].request_id
    assert failure.outcome is ModelRequestOutcome.CONTEXT_EXCEEDED
    for request in requests:
        assert (
            sum(
                isinstance(event, AssistantMessageEvent | ModelRequestFailedEvent)
                and event.request_id == request.request_id
                for event in events
            )
            == 1
        )


async def test_context_overflow_without_a_spare_run_step_fails_without_compacting():
    async with overflow_on_third_request(default_steps=3) as overflow:
        with pytest.raises(ContextLengthExceeded):
            await overflow.session.run("new question", max_steps=1)
        assert not overflow.summaries.sources
        assert len(overflow.model.requests) == 3
        assert_each_request_ends_once(overflow)


async def test_context_overflow_retry_uses_the_run_step_limit_over_the_default():
    async with overflow_on_third_request(default_steps=1) as overflow:
        result = await overflow.session.run("new question", max_steps=3)
        assert result.completed and result.text == "recovered"
        assert len(overflow.summaries.sources) == 1
        assert len(overflow.model.requests) == 4
        assert_each_request_ends_once(overflow)


def window_recording_app(model: ScriptedModel, windows: list[int | None]) -> Application:
    return Application(
        model=model,
        context=Context(
            compaction=Compaction(
                trigger=lambda state: windows.append(state.context_window) or False
            )
        ),
    )


async def test_replacement_model_with_a_smaller_window_applies_its_limit_until_unmounted():
    original = ScriptedModel(["first", "restored"], info=ModelInfo("original", 8000))
    replacement = ScriptedModel(["second"], info=ModelInfo("replacement", 300))
    windows = []
    async with window_recording_app(original, windows).session() as session:
        await session.run("hello")
        assert windows[-1] == 8000
        handle = await session.mount(Service(Model, replacement))
        with pytest.raises(ContextBudgetExceeded) as error:
            await session.run("x" * 1000)
        assert error.value.limit == 300
        assert not replacement.requests
        assert windows[-1] == 300
        await handle.aclose()
        assert (await session.run("again")).text == "restored"
        assert session.last(ModelRequestedEvent).model.name == "original"
        assert windows[-1] == 8000


async def test_unmounting_a_larger_replacement_window_restores_the_original_limit():
    original = ScriptedModel(["first", "restored"], info=ModelInfo("original", 300))
    replacement = ScriptedModel(["second"], info=ModelInfo("replacement", 8000))
    windows = []
    async with window_recording_app(original, windows).session() as session:
        await session.run("hello")
        assert windows[-1] == 300
        handle = await session.mount(Service(Model, replacement))
        assert (await session.run("x" * 1000)).text == "second"
        assert session.last(ModelRequestedEvent).model.name == "replacement"
        assert windows[-1] == 8000
        await handle.aclose()
        with pytest.raises(ContextBudgetExceeded) as error:
            await session.run("again")
        assert error.value.limit == 300
        assert windows[-1] == 300


async def test_explicit_loop_window_still_wins_after_model_replacement():
    original = ScriptedModel([], info=ModelInfo("original", context_window=64))
    replacement = ScriptedModel(["done"], info=ModelInfo("replacement", context_window=64))
    windows = []
    async with Application(
        model=original,
        context=Context(
            max_tokens=2000,
            compaction=Compaction(
                trigger=lambda state: windows.append(state.context_window) or False
            ),
        ),
    ).session() as session:
        await session.mount(Service(Model, replacement))
        with pytest.raises(ContextBudgetExceeded) as error:
            await session.run("x" * 1000)
        assert error.value.limit == 64
        assert windows == [64]


async def test_manual_compaction_uses_the_replacement_model():
    original = ScriptedModel(["old answer " * 100, "kept"], info=ModelInfo("original"))
    replacement = ScriptedModel(["brief summary"], info=ModelInfo("replacement", max_output=2048))
    async with Application(
        model=original,
        context=Context(compaction=Compaction(trigger=lambda state: False, keep_last_steps=1)),
    ).session() as session:
        await session.run("old question " * 100)
        await session.run("retained")
        await session.mount(Service(Model, replacement))
        assert await session.compact() is not None
        assert len(replacement.requests) == 1
        assert len(original.requests) == 2


@pytest.mark.parametrize(
    "factory",
    [
        lambda: Compaction(
            trigger=every_turns(1), summarizer=ExtractiveSummarizer(), keep_last_steps=-1
        ),
        lambda: Compaction(
            trigger=every_turns(1),
            summarizer=ExtractiveSummarizer(),
            keep_last_steps=True,
        ),
        lambda: Compaction(
            trigger=every_turns(1),
            summarizer=ExtractiveSummarizer(),
            max_summary_tokens=0,
        ),
        lambda: Compaction(trigger=every_turns(0), summarizer=ExtractiveSummarizer()),
        lambda: Compaction(trigger=every_turns(True), summarizer=ExtractiveSummarizer()),
        lambda: Compaction(trigger=at_ratio(float("nan")), summarizer=ExtractiveSummarizer()),
        lambda: Service(ContextBudget, ContextBudget(limit=0)),
        lambda: Service(ContextBudget, ContextBudget(reserve_tokens=-1)),
    ],
)
def test_policy_configuration_is_validated(factory):
    with pytest.raises(ValueError):
        factory()
