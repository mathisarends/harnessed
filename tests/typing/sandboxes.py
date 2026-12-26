from collections.abc import Callable
from pathlib import Path
from typing import assert_type, override

from harnessed import Plugin, Session
from harnessed.filesystem import FilesystemBackend, SearchResult
from harnessed.integrations.bubblewrap import BubblewrapSandbox
from harnessed.integrations.docker import DockerSandbox
from harnessed.integrations.sandbox import Sandbox, SandboxBackend, Workspace
from harnessed.shell import ShellBackend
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


def configure(backend: Callable[[], SandboxBackend]) -> list[Sandbox]:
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
    assert_type(shell, ShellBackend)
    assert_type(filesystem, FilesystemBackend)
    await shell.run(["python3", "--version"], cwd=Path(), timeout_seconds=30)
    assert_type(await filesystem.read(Path("file.txt")), str)
    assert_type(await filesystem.read_bytes(Path("result.bin"), limit=1024), bytes)
    assert_type(await filesystem.grep("TODO", pattern="**/*.py", limit=20), SearchResult)
