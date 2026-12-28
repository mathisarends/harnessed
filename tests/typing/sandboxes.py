from collections.abc import Callable
from pathlib import Path
from typing import assert_type, override

from harnessed import Plugin, Session
from harnessed.filesystem import Filesystem, SearchResult
from harnessed.integrations.bubblewrap import BubblewrapSandbox
from harnessed.integrations.docker import DockerSandbox, DockerSandboxInstance, DockerSandboxRef
from harnessed.integrations.sandbox import Sandbox, SandboxRuntime, Workspace, WorkspaceSnapshot
from harnessed.shell import ProcessResult, Shell
from harnessed.workspace import Blob, Directory, Json, JsonLines, Mount, Scratch, Text


class AnalysisFiles(Plugin):
    @override
    def workspace(self) -> Directory:
        return Directory(
            Mount("inputs", Directory(Mount("title", Text("Playlist")))),
            Mount("image", Blob(lambda: Path("image.png").open("rb"))),
            Mount("tracks.jsonl", JsonLines(lambda: [{"id": 1}])),
            Mount("metadata.json", Json({"name": "Example"})),
            Mount("scratch", Scratch()),
        )


def configure(backend: Callable[[], SandboxRuntime]) -> list[Sandbox]:
    workspace = Workspace.copy_from("./project")
    assert_type(Workspace.mount("./project"), Workspace)
    docker = DockerSandbox(image="python:3.12-slim", workspace=workspace)
    bubblewrap = BubblewrapSandbox(rootfs="/srv/rootfs", workspace=workspace)
    custom = Sandbox(backend=backend, workspace=workspace)
    assert_type(docker, DockerSandbox)
    assert_type(bubblewrap, BubblewrapSandbox)
    return [docker, bubblewrap, custom, DockerSandbox(image="python:3.12-slim")]


async def use_services(sandbox: Sandbox, session: Session) -> None:
    box = session.plugin(sandbox)
    assert_type(box, Sandbox)
    shell = box.shell
    filesystem = box.filesystem
    assert_type(shell, Shell)
    assert_type(filesystem, Filesystem)
    assert_type(await shell.run(["python3", "--version"]), ProcessResult)
    assert_type(await filesystem.read("file.txt"), str)
    assert_type(await filesystem.read_bytes(Path("result.bin"), limit=1024), bytes)
    assert_type(await filesystem.grep("TODO", pattern="**/*.py", limit=20), SearchResult)


async def managed_workspace(docker: DockerSandbox, session: Session) -> None:
    assert_type(await session.plugin(docker).snapshot(), WorkspaceSnapshot)
    async with docker.temporary() as temporary:
        assert_type(temporary, DockerSandboxInstance)
    ref = await docker.create()
    assert_type(ref, DockerSandboxRef)
    async with docker.connect(ref) as sandbox:
        assert_type(sandbox, DockerSandboxInstance)
        assert_type(sandbox.ref, DockerSandboxRef)
        assert_type(sandbox.shell, Shell)
        assert_type(sandbox.filesystem, Filesystem)
        snapshot = await sandbox.snapshot()
        assert_type(snapshot, WorkspaceSnapshot)
    await docker.remove(ref)
    restored = await docker.restore(WorkspaceSnapshot.from_bytes(snapshot.data))
    assert_type(restored, DockerSandboxRef)
    await docker.remove(restored)
