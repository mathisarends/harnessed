import asyncio
import io
import json
from dataclasses import dataclass
from typing import override

import pytest

from harnessed import Agent, Plugin, PluginValidation, Service, needs, observes
from harnessed.errors import (
    ConfigError,
    DeclarationError,
    PluginDependencyWarning,
    SandboxError,
    WorkspaceConflict,
)
from harnessed.plugins import Sandbox
from harnessed.sandbox import SandboxLimits, Workspace
from harnessed.sessions import SessionValue
from harnessed.testing import FakeShell, InMemoryFilesystem, ScriptedModel
from harnessed.workspace import (
    Blob,
    Directory,
    Json,
    JsonLines,
    LocalDirectory,
    Mount,
    Scratch,
    Text,
)


class CopyBackend:
    def __init__(self):
        self.shell = FakeShell()
        self.filesystem = InMemoryFilesystem()
        self.files = {}
        self.directories = set()
        self.source = None
        self.closed = False

    async def start(self, config):
        self.source = config.workspace.path
        for path in self.source.rglob("*"):
            name = path.relative_to(self.source).as_posix()
            if path.is_dir():
                self.directories.add(name)
            else:
                self.files[name] = path.read_bytes()

    async def aclose(self):
        self.closed = True


@dataclass(frozen=True, slots=True)
class Track:
    title: str


class Catalog(Plugin, provides=True):
    tracks = SessionValue(list[Track], key="workspace.tracks", default=[])


class ResearchFiles(Directory):
    def __init__(self, catalog):
        super().__init__(Mount("tracks.jsonl", JsonLines(catalog.tracks.get)))


class Research(Plugin):
    catalog = needs(Catalog)

    @override
    def workspace(self):
        return Directory(
            Mount("research", ResearchFiles(self.catalog)),
            Mount("scratch", Scratch()),
        )


class Files(Plugin):
    def __init__(self, *mounts, name=None):
        super().__init__(name=name)
        self.mounts = mounts

    @override
    def workspace(self):
        return Directory(*self.mounts)


def recording_sandbox(copies):
    def factory():
        backend = CopyBackend()
        copies.append(backend)
        return backend

    return Sandbox(backend=factory)


async def test_only_active_contributors_can_supply_inputs_before_sandbox_start():
    class Labelled(Plugin):
        label = needs(str)

        def workspace(self):
            return Directory(Mount("label", Text(self.label)))

    class Delayed(Plugin, needs=(int,)):
        def workspace(self):
            return Directory(Mount("ready", Scratch()))

    copies = []
    agent = Agent(
        model=ScriptedModel([]),
        plugins=[Labelled(), Delayed(), recording_sandbox(copies), Service(str, "old")],
        plugin_validation=PluginValidation.WARN,
    )
    with pytest.warns(PluginDependencyWarning, match="Delayed requires int"):
        async with agent.session() as session:
            await session.mount(Service(str, "new"))
            assert not copies
            await session.mount(Service(int, 1))
            assert copies[0].files == {"label": b"new"}


async def test_contributor_reactivation_keeps_the_running_sandbox_and_result():
    contributions = []
    activations = []

    class Inputs(Plugin):
        label = observes(str)

        async def setup(self, scope):
            activations.append(self.label)

        def workspace(self):
            contributions.append(self.label)
            return Directory(Mount("input.txt", Text("initial")))

    copies = []
    sandbox = recording_sandbox(copies)
    agent = Agent(model=ScriptedModel([]), plugins=[sandbox, Inputs()])
    async with agent.session() as session:
        original = session.plugin(sandbox)
        await original.filesystem.write("result.txt", "work in progress")
        async with session.mount(Service(str, "temporary")):
            assert session.plugin(sandbox) is original
            assert await original.filesystem.read("result.txt") == "work in progress"
        await session.scope.settle()
        assert session.plugin(sandbox) is original
        assert await original.filesystem.read("result.txt") == "work in progress"
        assert activations == [None, "temporary", None]
        assert contributions == [None]
        assert len(copies) == 1 and not copies[0].closed
    assert copies[0].closed


async def test_reused_iterator_tree_is_identical_in_two_mounts_and_concurrent_sessions():
    visits = []

    def rows():
        visits.append("started")
        for title in ("First", "Second"):
            yield Track(title)

    tree = Directory(Mount("rows.jsonl", JsonLines(rows())))
    inputs = Files(Mount("left", tree), Mount("right", tree))
    copies = []

    agent = Agent(model=ScriptedModel([]), plugins=[inputs, recording_sandbox(copies)])

    async def open_session():
        async with agent.session():
            pass

    assert not visits
    await asyncio.gather(open_session(), open_session())
    assert visits == ["started"]
    expected = b'{"title":"First"}\n{"title":"Second"}\n'
    files = {"left/rows.jsonl": expected, "right/rows.jsonl": expected}
    assert [copy.files for copy in copies] == [files, files]


async def test_json_lines_factory_reads_fresh_rows_per_mount():
    titles = iter(["First", "Second"])
    rows = JsonLines(lambda: iter([Track(next(titles))]))
    inputs = Files(Mount("first", rows), Mount("second", rows))
    backend = CopyBackend()
    agent = Agent(model=ScriptedModel([]), plugins=[inputs, Sandbox(backend=lambda: backend)])
    async with agent.session():
        assert backend.files == {"first": b'{"title":"First"}\n', "second": b'{"title":"Second"}\n'}


async def test_replayed_json_lines_count_towards_the_whole_transfer_limit():
    rows = JsonLines(iter(["a" * 150]))
    inputs = Files(Mount("first", rows), Mount("second", rows))
    sandbox = Sandbox(backend=CopyBackend, limits=SandboxLimits(max_transfer_bytes=256))
    agent = Agent(model=ScriptedModel([]), plugins=[inputs, sandbox])
    with pytest.raises(SandboxError, match="max_transfer_bytes"):
        async with agent.session():
            pytest.fail("The second copy exceeds the transfer limit")


async def test_interrupted_json_lines_iterator_cannot_publish_a_partial_snapshot():
    def rows():
        yield "a" * 300
        pytest.fail("The transfer limit must stop iteration")

    inputs = Files(Mount("rows", JsonLines(rows())))
    sandbox = Sandbox(backend=CopyBackend, limits=SandboxLimits(max_transfer_bytes=256))
    agent = Agent(model=ScriptedModel([]), plugins=[inputs, sandbox])
    with pytest.raises(SandboxError, match="max_transfer_bytes"):
        async with agent.session():
            pytest.fail("Oversized copy")
    with pytest.raises(DeclarationError, match="fresh rows callback"):
        async with agent.session():
            pytest.fail("Interrupted iterator")


async def test_workspace_uses_active_services_and_restored_state_in_any_plugin_order():
    copies = []
    sandbox = recording_sandbox(copies)
    deck = Files(Mount("deck", Directory(Mount("tracks.jsonl", JsonLines([{"id": 1}])))))
    agent = Agent(model=ScriptedModel([]), plugins=[sandbox, Research(), deck, Catalog()])
    async with agent.session() as first:
        await first.plugin(Catalog).tracks.set([Track("Über"), Track("Again")])
        assert copies[0].files["research/tracks.jsonl"] == b""
        assert copies[0].directories == {"deck", "research", "scratch"}
        state = first.state()
    async with agent.session(state=state):
        assert copies[1].files["research/tracks.jsonl"] == (
            '{"title":"Über"}\n{"title":"Again"}\n'.encode()
        )
        assert copies[1].files["deck/tracks.jsonl"] == b'{"id":1}\n'
        assert copies[0].source != copies[1].source
        assert not copies[1].source.exists()
    assert copies[0].closed and copies[1].closed


async def test_copy_combines_generated_files_binary_streams_and_filtered_local_sources(tmp_path):
    (tmp_path / "empty").mkdir()
    (tmp_path / "image.png").write_bytes(b"\x89PNG")
    (tmp_path / ".env").write_text("private")
    stream = io.BytesIO(b"\x00\xff")
    plugin = Files(
        Mount("a b.mp4", Blob(lambda: stream)),
        Mount("notes", Text(lambda: "Ünicode")),
        Mount("tracks.json", Json(lambda: [Track("First")])),
        Mount("project", LocalDirectory(tmp_path)),
    )
    backend = CopyBackend()
    sandbox = Sandbox(backend=lambda: backend)
    async with Agent(model=ScriptedModel([]), plugins=[plugin, sandbox]).session():
        assert stream.closed
        assert backend.directories == {"project", "project/empty"}
        assert set(backend.files) == {"a b.mp4", "notes", "tracks.json", "project/image.png"}
        assert backend.files["a b.mp4"] == b"\x00\xff"
        assert backend.files["project/image.png"] == b"\x89PNG"
        assert backend.files["notes"].decode() == "Ünicode"
        assert json.loads(backend.files["tracks.json"]) == [{"title": "First"}]


@pytest.mark.parametrize("name", ["", ".", "..", "a/b", "/absolute", "a\\b", "C:drive", "a\0b"])
def test_mount_requires_one_portable_name(name):
    with pytest.raises(ConfigError, match="single workspace name"):
        Mount(name, Text("no"))


async def test_duplicate_root_reports_both_owners_before_reading_sources_or_starting():
    def unexpected():
        pytest.fail("Conflicting inputs must fail before loading or starting")

    first = Files(Mount("research", Blob(unexpected)), name="Tracks")
    second = Files(Mount("research", Directory()), name="Albums")
    agent = Agent(model=ScriptedModel([]), plugins=[first, Sandbox(backend=unexpected), second])
    with pytest.raises(WorkspaceConflict, match=r"/workspace/research.*Tracks.*Albums"):
        async with agent.session():
            pytest.fail("Duplicate mount")


async def test_nested_duplicate_reports_full_path():
    folder = Directory(Mount("name", Text("one")), Mount("name", Text("two")))
    files = Files(Mount("research", folder))
    with pytest.raises(WorkspaceConflict, match="/workspace/research/name"):
        async with Agent(
            model=ScriptedModel([]), plugins=[Sandbox(backend=CopyBackend), files]
        ).session():
            pytest.fail("Duplicate file")


async def test_transfer_limit_counts_all_sources_and_closes_partial_stream():
    stream = io.BytesIO(b"a" * 1000)
    files = Files(Mount("first", Text("a" * 128)), Mount("second", Blob(lambda: stream)))
    backend = CopyBackend()
    sandbox = Sandbox(backend=lambda: backend, limits=SandboxLimits(max_transfer_bytes=256))
    with pytest.raises(SandboxError, match="max_transfer_bytes"):
        async with Agent(model=ScriptedModel([]), plugins=[files, sandbox]).session():
            pytest.fail("Oversized copy")
    assert stream.closed and backend.closed
    assert backend.source is None


@pytest.mark.parametrize("kind", ["copy", "mount"])
async def test_explicit_workspaces_cannot_be_overlaid(tmp_path, kind):
    source = Workspace.mount(tmp_path) if kind == "mount" else Workspace.copy_from(tmp_path)
    sandbox = Sandbox(backend=CopyBackend, workspace=source)
    agent = Agent(model=ScriptedModel([]), plugins=[Files(Mount("x", Scratch())), sandbox])
    with pytest.raises(DeclarationError, match="without an explicit workspace"):
        async with agent.session():
            pytest.fail("Ambiguous workspace")


async def test_empty_sandbox_and_late_contributions():
    backend = CopyBackend()
    sandbox = Sandbox(backend=lambda: backend)
    async with Agent(model=ScriptedModel([]), plugins=[sandbox]).session() as session:
        assert backend.files == {} and backend.directories == set()
        with pytest.raises(DeclarationError, match="before opening"):
            await session.mount(Files(Mount("late", Text("file"))))


async def test_failed_backend_start_removes_the_temporary_snapshot():
    class FailedStart(CopyBackend):
        async def start(self, config):
            await super().start(config)
            raise SandboxError("unavailable")

    backend = FailedStart()
    files = Files(Mount("private", Text("input")))
    agent = Agent(model=ScriptedModel([]), plugins=[files, Sandbox(backend=lambda: backend)])
    with pytest.raises(SandboxError, match="unavailable"):
        async with agent.session():
            pytest.fail("Startup failed")
    assert backend.files["private"] == b"input"
    assert backend.closed and not backend.source.exists()


async def test_wrong_workspace_return_type_fails_before_backend_start():
    class Invalid(Plugin):
        def workspace(self):
            return Mount("misplaced", Scratch())

    backend = CopyBackend()
    agent = Agent(model=ScriptedModel([]), plugins=[Invalid(), Sandbox(backend=lambda: backend)])
    with pytest.raises(DeclarationError, match=r"Invalid.workspace\(\) must return a Directory"):
        async with agent.session():
            pytest.fail("Expected a root directory")
    assert backend.source is None


def test_workspace_is_a_synchronous_provider():
    with pytest.raises(DeclarationError, match="synchronous"):

        class Invalid(Plugin):
            async def workspace(self):
                return Directory()
