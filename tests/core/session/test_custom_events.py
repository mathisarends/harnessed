from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

import pytest
from pydantic import TypeAdapter

from harnessed import Agent, Inject, Plugin, RunResult, ToolContext, events, tool
from harnessed.events.registry import EventRegistry
from harnessed.events.stream import RunResultEvent, StreamEvent
from harnessed.runtime.mounts import SessionMounts
from harnessed.testing import ScriptedModel, call
from tests._audit import Audit


class ProjectEventKind(StrEnum):
    INDEXED = "project.indexed"


@dataclass(frozen=True, slots=True)
class ProjectIndexed(events.RecordedEvent):
    files: int
    type: Literal[ProjectEventKind.INDEXED] = field(default=ProjectEventKind.INDEXED, kw_only=True)


@dataclass(frozen=True, slots=True)
class IndexProgress(events.TransientEvent):
    text: str
    type: Literal["project.progress"] = field(default="project.progress", kw_only=True)


@dataclass(frozen=True, slots=True)
class ReindexedProject(events.RecordedEvent):
    files: int
    type: Literal[ProjectEventKind.INDEXED] = field(default=ProjectEventKind.INDEXED, kw_only=True)


class Reindexer(Plugin):
    emits = (ReindexedProject,)


class Indexer(Plugin):
    emits = (ProjectIndexed, IndexProgress)

    @tool(readonly=True)
    async def index(self, *, ctx: Inject[ToolContext]) -> str:
        await ctx.emit(IndexProgress("Indexing"))
        await ctx.emit(ProjectIndexed(42))
        return "indexed"


async def test_custom_audit_events_are_separate_from_conversation_state():
    model = ScriptedModel([call(Indexer.index), "done"])
    async with Agent(model=model, plugins=[Indexer()]).session() as session:
        audit = Audit(session)
        async with session.stream("Index") as run_stream:
            live = [event async for event in run_stream]
        assert next(event for event in live if isinstance(event, IndexProgress)).text == "Indexing"
        assert next(event for event in live if isinstance(event, ProjectIndexed)).files == 42
        assert not any(isinstance(event, IndexProgress) for event in audit.events)
        assert any(isinstance(event, ProjectIndexed) for event in audit.events)
        state = live[-1].result.state
    fresh_model = ScriptedModel([])
    async with Agent(model=fresh_model).session(state=state) as restored:
        assert not restored.events and fresh_model.requests == []
        assert restored.messages[-1].text == "done"


async def test_a_mount_block_releases_its_events_when_it_ends():
    async with Agent(model=ScriptedModel([])).session() as session:
        audit = Audit(session)
        async with session.mount(Indexer()):
            await session.emit(ProjectIndexed(3))
        with pytest.raises(TypeError, match="registered"):
            await session.emit(ProjectIndexed(4))
        async with session.mount(Reindexer()):
            await session.emit(ReindexedProject(5))
        assert [event.files for event in audit.events] == [3, 5]


async def test_named_mount_releases_its_event_tag_for_a_replacement():
    async with Agent(model=ScriptedModel([])).session() as session:
        mounts = session.scope[SessionMounts]
        await mounts.mount("index", Indexer())
        with pytest.raises(ValueError, match="Duplicate event tag"):
            await mounts.mount("replacement", Reindexer())
        assert list(mounts) == ["index"]
        await session.emit(ProjectIndexed(1))
        await mounts.unmount("index")
        await mounts.mount("replacement", Reindexer())
        with pytest.raises(TypeError, match="registered"):
            await session.emit(ProjectIndexed(2))
        await session.emit(ReindexedProject(3))
        assert list(mounts) == ["replacement"]


async def test_event_catalogs_are_isolated_between_configurations():
    async with Agent(model=ScriptedModel([]), plugins=[Indexer()]).session() as session:
        await session.emit(ProjectIndexed(1))
    async with Agent(model=ScriptedModel([])).session() as bare:
        with pytest.raises(TypeError, match="registered"):
            await bare.emit(ProjectIndexed(2))


def test_a_tag_is_free_again_once_every_registration_is_released():
    registry = EventRegistry()
    registry.register([ProjectIndexed, ProjectIndexed])
    registry.release([ProjectIndexed])
    assert registry.kind(ProjectEventKind.INDEXED) is ProjectIndexed
    with pytest.raises(ValueError, match="Duplicate"):
        registry.register([ReindexedProject])
    registry.release([ProjectIndexed])
    registry.register([ReindexedProject])
    assert registry.kind(ProjectEventKind.INDEXED) is ReindexedProject


def test_registry_rejects_collisions_atomically():
    registry = EventRegistry([ProjectIndexed])

    @dataclass(frozen=True)
    class Collision(events.RecordedEvent):
        type: Literal[ProjectEventKind.INDEXED] = "project.indexed"

    with pytest.raises(ValueError, match="Duplicate"):
        registry.register([IndexProgress, Collision])
    with pytest.raises(TypeError, match="registered"):
        registry.validate(IndexProgress("not committed"))


def test_plugins_cannot_claim_or_emit_the_terminal_stream_event():
    @dataclass(frozen=True)
    class Impostor(events.TransientEvent):
        type: Literal["run.result"] = "run.result"

    registry = EventRegistry()
    with pytest.raises(ValueError, match="Duplicate"):
        registry.register([Impostor])
    with pytest.raises(TypeError, match="registered"):
        registry.validate(RunResultEvent(RunResult("done", ())))


def test_full_builtin_and_application_unions_support_schemas_and_terminal_results():
    annotation = events.LogEvent | StreamEvent[object] | ProjectIndexed
    adapter = TypeAdapter(annotation)
    assert adapter.json_schema()["$defs"]["ProjectIndexed"]["properties"]["files"] == {
        "title": "Files",
        "type": "integer",
    }
    assert adapter.validate_json(adapter.dump_json(ProjectIndexed(3))) == ProjectIndexed(3)
    registry = EventRegistry([ProjectIndexed])
    value = RunResultEvent(RunResult("done", (ProjectIndexed(3),), _output=None))
    restored = adapter.validate_json(adapter.dump_json(value), context={"events": registry})
    assert restored.result.events == (ProjectIndexed(3),)

    stream = TypeAdapter(StreamEvent[str])
    assert stream.json_schema()["discriminator"]["propertyName"] == "type"
    result = RunResultEvent(RunResult("done", (), _output="typed output"))
    assert stream.validate_json(stream.dump_json(result)).result.output == "typed output"


def test_mutable_untagged_and_builtin_subclass_events_are_not_extension_points():
    @dataclass
    class Mutable(events.RecordedEvent):
        type: Literal["project.mutable"] = "project.mutable"

    @dataclass(frozen=True)
    class Untagged(events.RecordedEvent):
        type: str = "project.untagged"

    @dataclass(frozen=True)
    class Unsafe(events.ToolCallRequestedEvent, events.RecordedEvent):
        type: Literal["project.unsafe"] = field(default="project.unsafe", kw_only=True)

    @dataclass(frozen=True)
    class RootOnly(events.SessionEvent):
        type: Literal["project.root"] = field(default="project.root", kw_only=True)

    @dataclass(frozen=True)
    class UnsafeLive(events.TextDeltaEvent):
        type: Literal["project.unsafe.live"] = field(default="project.unsafe.live", kw_only=True)

    for kind in (Mutable, Untagged, Unsafe, RootOnly, UnsafeLive):
        with pytest.raises(TypeError):
            EventRegistry([kind])
