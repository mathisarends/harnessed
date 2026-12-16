import asyncio
import gc
import json
import weakref
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from harnessed import Agent, Compaction, Context, Plugin, tool
from harnessed.context import every_turns
from harnessed.errors import SessionClosed, SessionFormatError
from harnessed.events import TurnEndedEvent, TurnStartedEvent
from harnessed.events.stream import TurnResultEvent
from harnessed.kernel import PluginScope, Scope, needs
from harnessed.models import ImageReference, UserMessage
from harnessed.plugins import LatestObservationOnly, ToolOutputPreview
from harnessed.plugins.spill import SpillStore
from harnessed.sessions import SessionContext, SessionState
from harnessed.sessions.log import SessionLog
from harnessed.sessions.values import PluginValues
from harnessed.testing import ExtractiveSummarizer, ScriptedModel, call


async def test_roundtrip_continuation_matches_a_live_conversation_and_uses_current_configuration():
    model = ScriptedModel(["first", "second", "third"])
    agent = Agent(model=model, instructions="Original instructions.")
    async with agent.session() as session:
        await session.scope[PluginValues].commit("customer", "one")
        first = await session.run("Remember this.")
        saved = first.state.to_json()
        await session.run("Continue.")
        expected = model.requests[-1].messages
    restored = SessionState.from_json(saved)
    async with agent.session(state=restored) as session:
        await session.run("Continue.")
        actual = model.requests[-1].messages
        assert [(m.role, m.text) for m in actual] == [(m.role, m.text) for m in expected]
        assert session.state().plugin_values == {"customer": "one"}
        assert not session.events and not session.turns
    newer = ScriptedModel(["updated"])
    async with Agent(model=newer, instructions="New instructions.").session(
        state=restored
    ) as session:
        await session.scope[PluginValues].commit("customer", "two")
        result = await session.run("Update.")
        assert result.state.plugin_values == {"customer": "two"}
    assert newer.requests[0].messages[0].text == "New instructions."
    assert sum(m.id == "system" for m in newer.requests[0].messages) == 1
    assert restored.to_json() == saved


async def test_two_imports_are_independent_and_snapshots_are_immutable():
    agent = Agent(model=ScriptedModel(["seed", "a", "b"]))
    state = (await agent.run("Initial.")).state
    saved = state.to_json()
    async with agent.session(state=state) as a, agent.session(state=state) as b:
        await a.scope[PluginValues].commit("branch", "a")
        result_a = await a.run("Approach A.")
        assert "branch" not in b.state().plugin_values
        result_b = await b.run("Approach B.")
    assert state.to_json() == saved
    assert result_a.state.plugin_values == {"branch": "a"}
    assert not result_b.state.plugin_values
    with pytest.raises(FrozenInstanceError):
        state.compacted_through = 2
    with pytest.raises(TypeError):
        state.plugin_values["branch"] = "changed"


@pytest.mark.parametrize("change", ["incomplete_tools", "duplicate_position"])
async def test_state_decoder_rejects_invalid_and_incomplete_values(change):
    state = (await Agent(model=ScriptedModel(["done"])).run("Hello.")).state
    value = json.loads(state.to_json())
    if change == "incomplete_tools":
        value["history"][-1]["message"]["tool_calls"] = [
            {"id": "call", "name": "work", "arguments": {}}
        ]
    else:
        value["history"][-1]["position"] = value["history"][0]["position"]
    with pytest.raises(SessionFormatError):
        SessionState.from_json(json.dumps(value))


async def test_state_decoder_ignores_fields_it_does_not_know():
    state = (await Agent(model=ScriptedModel(["done"])).run("Hello.")).state
    value = {**state.to_dict(), "version": 6, "runtime": {}}
    value["history"][0]["added_later"] = True
    assert SessionState.from_dict(value) == state


async def test_images_survive_serialization_and_owner_cleanup_and_fail_integrity_checks():
    agent = Agent(model=ScriptedModel(["seen", "continued"]))
    async with agent.session() as session:
        ref = await session.assets.put(b"\x00\xffimage", media_type="image/png")
        first = await session.run(UserMessage((ImageReference(ref),)))
    state = SessionState.from_json(first.state.to_json())
    assert state.assets[0].data == b"\x00\xffimage"
    async with agent.session(state=state) as restored:
        assert await restored.assets.read(ref) == b"\x00\xffimage"
        await restored.run("Continue.")
    value = json.loads(state.to_json())
    value["assets"][0]["data"] = "Y29ycnVwdA=="
    with pytest.raises(SessionFormatError):
        SessionState.from_json(json.dumps(value))


async def test_compaction_releases_discarded_objects_and_exports_only_active_context():
    model = ScriptedModel(["first", "second", "third"])
    compaction = Compaction(
        trigger=lambda _: False,
        keep_last_steps=1,
        summarizer=ExtractiveSummarizer(),
        max_summary_tokens=8,
    )
    async with Agent(model=model, context=Context(compaction=compaction)).session() as session:
        first = await session.run("old context " * 500)
        old = weakref.ref(first.state.history[0].message)
        frozen = first.state.to_json()
        await session.run("kept")
        assert await session.compact() is not None
        compacted = session.state()
        assert len(compacted.history) == 3
        assert len(compacted.turns) == 1
        assert first.state.to_json() == frozen
        first = None
        model.requests.clear()
        await asyncio.sleep(0)  # Release completed task callbacks from the previous turn.
        gc.collect()
        assert old() is None
        await session.run("new context " * 500)
        assert await session.compact() is not None
        again = SessionState.from_json(session.state().to_json())
        assert sum(entry.message.id.startswith("compaction:") for entry in again.history) == 1


async def test_spill_contents_survive_compaction_json_and_session_close():
    text = "large output " * 2000

    class Source(Plugin):
        @tool(readonly=True)
        def source(self) -> str:
            return text

    agent = Agent(
        model=ScriptedModel([call(Source.source), "stored", "continued"]),
        plugins=[Source(), ToolOutputPreview(threshold_tokens=32)],
        context=Context(
            compaction=Compaction(
                trigger=lambda _: False,
                keep_last_steps=1,
                summarizer=ExtractiveSummarizer(),
                max_summary_tokens=8,
            )
        ),
    )
    async with agent.session() as session:
        first = await session.run("Read.")
        ref = first.tool_calls[0][1].spill
        assert ref is not None
        assert await session.compact() is not None
        state = SessionState.from_json(session.state().to_json())
    async with agent.session(state=state) as restored:
        assert await restored.scope[SpillStore].read(ref.path, limit=16000) == text[:16000]
        await restored.run("Continue.")
    assert first.state.files[0].text == text


async def test_queued_stream_results_have_their_own_turn_boundary_state():
    agent = Agent(model=ScriptedModel(["one", "two"]))
    async with agent.session() as session:
        await session.pause()
        first = await session.submit("First.")
        second = await session.submit("Second.")
        assert session.state().history == ()
        await session.resume()
        two = await second.result()
        one = await first.result()
        assert [entry.message.text for entry in one.state.history] == ["First.", "one"]
        assert [entry.message.text for entry in two.state.history] == [
            "First.",
            "one",
            "Second.",
            "two",
        ]
        assert session.state() == two.state
    async with Agent(model=ScriptedModel(["streamed"])).session(state=one.state) as session:
        async with session.stream("Next.") as run_stream:
            events = [event async for event in run_stream]
        assert isinstance(events[-1], TurnResultEvent)
        assert events[-1].result.state.history[-1].message.text == "streamed"


async def test_reused_agent_retains_no_completed_runtime():
    refs: list[weakref.ReferenceType[SessionContext]] = []

    class Watch(Plugin, needs=(SessionContext,)):
        session = needs(SessionContext)

        async def setup(self, scope: PluginScope) -> None:
            refs.append(weakref.ref(self.session))

    agent = Agent(model=ScriptedModel(["done"] * 8), plugins=[Watch()])
    for _ in range(8):
        result = await agent.run("Hello.")
        assert len(result.state.history) == 2
    gc.collect()
    assert all(ref() is None for ref in refs)
    assert not hasattr(agent, "sessions")


async def test_default_state_images_and_spill_need_no_filesystem_writes(monkeypatch):
    class Source(Plugin):
        @tool(readonly=True)
        def source(self) -> str:
            return "large " * 3000

    def denied(*args, **kwargs):
        raise PermissionError("filesystem is read-only")

    monkeypatch.setattr(Path, "mkdir", denied)
    monkeypatch.setattr(Path, "write_bytes", denied)
    monkeypatch.setattr(Path, "write_text", denied)
    agent = Agent(
        model=ScriptedModel([call(Source.source), "done"]),
        plugins=[Source(), ToolOutputPreview(threshold_tokens=32)],
    )
    async with agent.session() as session:
        ref = await session.assets.put(b"pixels", media_type="image/png")
        result = await session.run(UserMessage((ImageReference(ref),)))
    assert SessionState.from_json(result.state.to_json()) == result.state


async def test_repeated_imports_compact_the_active_state_without_resurrecting_old_context():
    model = ScriptedModel([f"reply {index}" for index in range(10)])
    agent = Agent(
        model=model,
        instructions="Current instructions.",
        plugins=[LatestObservationOnly()],
        context=Context(
            compaction=Compaction(
                trigger=every_turns(1),
                keep_last_steps=1,
                max_summary_tokens=8,
                summarizer=ExtractiveSummarizer(),
            )
        ),
    )
    state = None
    for index in range(10):
        async with agent.session(state=state) as session:
            await session.scope[PluginValues].commit("iteration", str(index))
            session.observe(UserMessage(f"frame {index}"), source="browser", refs=(str(index),))
            result = await session.run(f"task {index} " * 200)
            state = SessionState.from_json(result.state.to_json())
            assert result.messages[-1].text == f"reply {index}"
            assert state.plugin_values == {"iteration": str(index)}
            assert len(state.history) < 12
            assert sum(entry.observation is not None for entry in state.history) == 1
            assert sum(entry.message.id.startswith("compaction:") for entry in state.history) <= 1
            assert not session.events and not session.turns
    assert state is not None and len(state.turns) <= 2
    assert sum(message.id == "system" for message in model.requests[-1].messages) == 1


async def test_queued_image_attachments_survive_earlier_turn_cleanup():
    model = ScriptedModel(["first", "second"])
    async with Agent(model=model).session() as session:
        await session.pause()
        ref = await session.assets.put(b"queued pixels", media_type="image/png")
        first = await session.submit("First")
        second = await session.submit(UserMessage((ImageReference(ref),)))
        await session.resume()
        assert not (await first.result()).state.assets
        result = await second.result()
        assert result.state.assets[0].data == b"queued pixels"


async def test_export_during_a_paused_turn_and_after_its_abort_are_both_valid():
    started, release = asyncio.Event(), asyncio.Event()

    class Work(Plugin):
        @tool(readonly=True)
        async def work(self) -> str:
            started.set()
            await release.wait()
            return "done"

    async with Agent(
        model=ScriptedModel([call(Work.work), "finished"]), plugins=[Work()]
    ).session() as session:
        handle = await session.submit("Work")
        await asyncio.wait_for(started.wait(), timeout=5)
        pausing = asyncio.create_task(session.pause())
        await asyncio.sleep(0)
        release.set()
        await asyncio.wait_for(pausing, timeout=5)
        exported = SessionState.from_json(session.state().to_json())
        assert [entry.message.text for entry in exported.history] == ["Work", "", "done"]
        await session.abort()
        result = await handle.result()
        assert SessionState.from_json(result.state.to_json()) == result.state


async def test_closing_a_paused_session_discards_queued_work_and_fails_its_live_handle():
    agent = Agent(model=ScriptedModel([]))
    async with agent.session() as session:
        await session.pause()
        handle = await session.submit("Queued work")
    with pytest.raises(SessionClosed):
        await handle.result()
    assert not session.inbox.pending and session.log.open_turn is None
    async with agent.session() as fresh:
        assert not fresh.messages and not fresh.inbox.pending


async def test_terminal_observer_failure_still_releases_execution_buffers():
    async with Scope() as scope:
        log = SessionLog("observer", scope=scope)

        def fail(event: TurnEndedEvent) -> None:
            raise RuntimeError("audit unavailable")

        scope.on(TurnEndedEvent, fail)
        await log.append(TurnStartedEvent("turn"))
        with pytest.raises(RuntimeError, match="audit unavailable"):
            await log.append(TurnEndedEvent("turn"))
        assert not log.events and not log.turns and not log.requests
        assert log.open_turn is None
