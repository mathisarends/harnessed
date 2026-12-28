import io
import os
import tarfile
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from harnessed import Agent
from harnessed.integrations.docker import DockerSandbox, DockerSandboxRef
from harnessed.integrations.sandbox import (
    SandboxBusyError,
    SandboxError,
    Workspace,
    WorkspaceSnapshot,
)
from harnessed.plugins import FileTools, ShellTools
from harnessed.testing import ScriptedModel, reply
from tests._commits import CommitRecorder

_IMAGE = os.environ.get("HARNESSED_SANDBOX_IMAGE", "python:3.12-slim")
_COMMAND_SECONDS = 10
_SHORT_SECONDS = 0.3

pytestmark = pytest.mark.skipif(
    os.environ.get("HARNESSED_TEST_DOCKER") != "1",
    reason="Requires a running Docker daemon and a pre-pulled Linux image",
)


@asynccontextmanager
async def managed(docker, snapshot=None):
    ref = await docker.create() if snapshot is None else await docker.restore(snapshot)
    try:
        yield ref
    finally:
        await docker.remove(ref)


async def test_temporary_sandbox_owns_connection_and_revokes_individual_mounts(tmp_path):
    docker = DockerSandbox(image=_IMAGE)
    async with docker.temporary() as sandbox:
        agent = Agent(model=ScriptedModel([]), plugins=[sandbox, FileTools(), ShellTools()])
        async with agent.session() as first:
            files = first.plugin(sandbox).filesystem
            await files.write(Path("data.txt"), "shared")
            launched = await sandbox.shell.run(
                [
                    "python3",
                    "-c",
                    "from subprocess import DEVNULL, Popen; print(Popen(['sleep', '60'], "
                    "start_new_session=True, stdout=DEVNULL, stderr=DEVNULL).pid)",
                ],
                cwd=Path(),
                timeout_seconds=_COMMAND_SECONDS,
            )
            assert launched.returncode == 0
            with pytest.raises(SandboxBusyError):
                async with agent.session():
                    pytest.fail("A connection cannot serve two sessions concurrently")
        async with agent.session() as second:
            check = await sandbox.shell.run(
                ["test", "!", "-e", f"/proc/{int(launched.stdout)}"],
                cwd=Path(),
                timeout_seconds=_COMMAND_SECONDS,
            )
            assert check.returncode == 0
            with pytest.raises(SandboxError, match="closed"):
                await files.write(Path("data.txt"), "stale")
            assert await second.plugin(sandbox).filesystem.read(Path("data.txt")) == "shared"
        destination = tmp_path / "saved.txt"
        await sandbox.export(source="data.txt", destination=destination)
        assert destination.read_text() == "shared"
        direct = sandbox.filesystem
    with pytest.raises(SandboxError, match="closed"):
        await direct.read(Path("data.txt"))
    with pytest.raises(SandboxError, match="closed"):
        async with agent.session():
            pytest.fail("The recipe outlived its connection")
    with pytest.raises(SandboxError, match="no longer exists"):
        async with docker.connect(sandbox.ref):
            pytest.fail("Temporary context leaked the container")


async def test_reconnect_after_deploy_preserves_workspace_without_reseeding(tmp_path):
    seed = tmp_path / "source.txt"
    seed.write_text("original")
    docker = DockerSandbox(image=_IMAGE, workspace=Workspace.copy_from(tmp_path))
    store = CommitRecorder()
    async with managed(docker) as ref:
        async with docker.connect(ref) as sandbox:
            agent = Agent(model=ScriptedModel([reply("saved")]), plugins=[sandbox])
            async with agent.session(id="c1", store=store) as session:
                files = session.plugin(sandbox).filesystem
                assert await files.read(Path("source.txt")) == "original"
                await files.write(Path("notes/findings.md"), "analysis")
                await session.run("remember this")
            with pytest.raises(SandboxBusyError):
                async with DockerSandbox(image=_IMAGE).connect(ref):
                    pytest.fail("Second owner acquired an active sandbox")
            with pytest.raises(SandboxBusyError):
                await docker.remove(ref)
        seed.unlink()
        deployed = DockerSandbox(image=_IMAGE)
        async with deployed.connect(DockerSandboxRef(ref.id)) as connected:
            agent = Agent(model=ScriptedModel([]), plugins=[connected])
            async with agent.session(id="c1", store=store) as resumed:
                files = resumed.plugin(connected).filesystem
                assert await files.read(Path("source.txt")) == "original"
                assert await files.read(Path("notes/findings.md")) == "analysis"
                assert resumed.state().history == store.history("c1")
    await docker.remove(ref)
    with pytest.raises(SandboxError, match="no longer exists"):
        async with docker.connect(ref):
            pytest.fail("Connect must not recreate missing infrastructure")


async def test_snapshot_restores_only_workspace_into_new_container(tmp_path):
    docker = DockerSandbox(image=_IMAGE)
    agent = Agent(model=ScriptedModel([]), plugins=[docker])
    async with agent.session() as session:
        shell = session.plugin(docker).shell
        created = await shell.run(
            [
                "sh",
                "-c",
                r"mkdir -p inputs/private; printf '\000\377' > inputs/private/data; "
                "chmod 750 inputs/private/data; chmod 700 inputs/private; chmod 555 inputs; "
                "mkdir empty; touch /tmp/tool",
            ],
            cwd=Path(),
            timeout_seconds=_COMMAND_SECONDS,
        )
        assert created.returncode == 0
        snapshot = await session.plugin(docker).snapshot()
    with tarfile.open(fileobj=io.BytesIO(snapshot.data)) as archive:
        assert sorted(archive.getnames()) == [
            "empty",
            "inputs",
            "inputs/private",
            "inputs/private/data",
        ]
    (tmp_path / "ignored.txt").write_text("do not seed")
    target = DockerSandbox(image=_IMAGE, workspace=Workspace.copy_from(tmp_path))
    async with (
        managed(target, WorkspaceSnapshot.from_bytes(snapshot.data)) as ref,
        target.connect(ref) as restored,
    ):
        assert await restored.filesystem.read_bytes("inputs/private/data") == b"\x00\xff"
        result = await restored.shell.run(
            [
                "sh",
                "-c",
                "test -d empty && test ! -e /tmp/tool && "
                "stat -c %a inputs inputs/private inputs/private/data",
            ],
            cwd=Path(),
            timeout_seconds=_COMMAND_SECONDS,
        )
        assert result.returncode == 0
        assert result.stdout.splitlines() == ["555", "700", "750"]
        assert not await restored.filesystem.exists(Path("ignored.txt"))
        await restored.filesystem.write(Path("new.txt"), "new")
        updated = await restored.snapshot()
        assert updated.data != snapshot.data


async def test_snapshot_rejects_links_and_releases_temporary_container():
    docker = DockerSandbox(image=_IMAGE)
    with pytest.raises(ValueError, match="links"):
        async with docker.temporary() as sandbox:
            result = await sandbox.shell.run(
                ["ln", "-s", "/tmp", "link"], cwd=Path(), timeout_seconds=_COMMAND_SECONDS
            )
            assert result.returncode == 0
            await sandbox.snapshot()
    with pytest.raises(SandboxError, match="no longer exists"):
        async with docker.connect(sandbox.ref):
            pytest.fail("Failure in the application must still release the container")


async def test_command_timeout_preserves_connection_and_managed_container():
    docker = DockerSandbox(image=_IMAGE)
    async with managed(docker) as ref:
        async with docker.connect(ref) as sandbox:
            await sandbox.filesystem.write(Path("keep"), "state")
            with pytest.raises(TimeoutError):
                await sandbox.shell.run(["sleep", "30"], cwd=Path(), timeout_seconds=_SHORT_SECONDS)
            assert await sandbox.filesystem.read(Path("keep")) == "state"
        async with docker.connect(ref) as new:
            assert await new.filesystem.read(Path("keep")) == "state"
