import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Literal

from harnessed import Agent, Compaction, Context, Plugin
from harnessed.context import every_turns
from harnessed.context.compaction import CompactionRequest, Summary
from harnessed.events import (
    CompactionAppliedEvent,
    MessageAppendedEvent,
    ReasoningDeltaEvent,
    RecordedEvent,
    TextDeltaEvent,
    ToolArgumentsDeltaEvent,
)
from harnessed.models import ModelChunk, ModelRequest, ToolCallDelta, UserMessage
from harnessed.sessions.hooks import SessionAppended
from harnessed.sessions.values import PluginValues
from harnessed.testing import CallbackModel, ScriptedModel
from tests._commits import CommitRecorder
from tests._coordination import release_on_exit


class Brief:
    async def summarize(self, request: CompactionRequest) -> Summary:
        return Summary("Earlier conversation.")


@dataclass(frozen=True)
class IndexedEvent(RecordedEvent):
    files: int
    type: Literal["project.indexed"] = field(default="project.indexed", kw_only=True)


async def test_token_deltas_are_live_without_entering_commits():
    store = CommitRecorder()
    entered, start = asyncio.Event(), asyncio.Event()
    ready, release = asyncio.Event(), asyncio.Event()
    before_tokens: list[int] = []
    live: list[TextDeltaEvent | ReasoningDeltaEvent | ToolArgumentsDeltaEvent] = []

    async def tokens(_request: ModelRequest) -> AsyncIterator[ModelChunk]:
        entered.set()
        await asyncio.wait_for(start.wait(), timeout=5)
        before_tokens.append(len(store.commits))
        for _ in range(1000):
            yield ModelChunk(
                text="x", reasoning="r", tool_call_delta=ToolCallDelta(0, "{}", "preview")
            )
        ready.set()
        await asyncio.wait_for(release.wait(), timeout=5)

    def observe(event: TextDeltaEvent | ReasoningDeltaEvent | ToolArgumentsDeltaEvent) -> None:
        live.append(event)

    async with Agent(model=CallbackModel(tokens)).session(id="stream", store=store) as session:
        session.scope.on(TextDeltaEvent, observe)
        session.scope.on(ReasoningDeltaEvent, observe)
        session.scope.on(ToolArgumentsDeltaEvent, observe)
        handle = await session.submit("Stream")
        with release_on_exit(release):
            await asyncio.wait_for(entered.wait(), timeout=5)
            # Settle request/observation metadata before measuring token-only traffic.
            await session.flush()
            start.set()
            await asyncio.wait_for(ready.wait(), timeout=5)
            assert len(live) == 3000
            # Give a stray delivery time to happen while only the live draft changes.
            await asyncio.sleep(0.05)
            assert len(store.commits) == before_tokens[0]
            assert not any(
                isinstance(event, TextDeltaEvent | ReasoningDeltaEvent | ToolArgumentsDeltaEvent)
                for event in store.events()
            )
            assert "x" * 1000 not in store.checkpoint("stream").to_json()
        result = await asyncio.wait_for(handle.result(), timeout=5)
        assert result.text == "x" * 1000
        assert store.history("stream")[-1].message.text == result.text
        assert len(store.commits) < 10


async def test_commits_hand_over_each_event_once_even_after_compaction_and_reopening():
    store = CommitRecorder()
    model = ScriptedModel(["first reply", "kept", "second reply", "third reply"])
    agent = Agent(
        model=model,
        context=Context(
            compaction=Compaction(trigger=every_turns(1), keep_last_steps=1, summarizer=Brief())
        ),
    )
    observed: list[RecordedEvent] = []

    def observe(event: SessionAppended) -> None:
        observed.append(event.event)

    first_input = "first input " * 500
    async with agent.session(id="archive", store=store) as session:
        session.scope.on(SessionAppended, observe)
        await session.run(first_input)
        await session.run("kept")
        await session.run("second input")
        assert any(isinstance(event, CompactionAppliedEvent) for event in observed)
        assert first_input not in [entry.message.text for entry in session.state().history]
        assert store.events() == observed

    before = len(store.commits)
    next_position = store.commits[-1].checkpoint.next_position
    async with agent.session(id="archive", store=store) as restored:
        assert len(store.commits) == before
        await restored.run("third input")
        new = [message for commit in store.commits[before:] for message in commit.messages]
        assert [m.position for m in new] == list(range(next_position, next_position + len(new)))
        assert "third input" in [message.message.text for message in new]
        assert not {first_input, "second input"} & {message.message.text for message in new}


async def test_pending_changes_keep_their_order_and_empty_flush_does_not_deliver():
    store = CommitRecorder()
    async with Agent(model=ScriptedModel([])).session(store=store) as session:
        await session.scope[PluginValues].commit("seed", "ready")
        before = len(store.commits)
        await session.emit(MessageAppendedEvent(UserMessage("first")))
        await session.emit(MessageAppendedEvent(UserMessage("second")))
        assert len(store.commits) == before
        await session.flush()
        commit = store.commits[-1]
        assert len(store.commits) == before + 1
        assert all(isinstance(event, MessageAppendedEvent) for event in commit.events)
        assert [message.position for message in commit.messages] == [0, 1]
        assert [message.message.text for message in commit.messages] == ["first", "second"]
        await session.flush()
        assert len(store.commits) == before + 1


async def test_custom_events_are_handed_over_but_not_stored_by_the_session():
    class Indexer(Plugin):
        emits = (IndexedEvent,)

    store = CommitRecorder()
    async with Agent(model=ScriptedModel([]), plugins=[Indexer()]).session(store=store) as session:
        await session.emit(IndexedEvent(42))
        commit = store.commits[-1]
        assert commit.events == (IndexedEvent(42),)
        assert commit.messages == ()
        assert "project.indexed" not in commit.checkpoint.to_json()
