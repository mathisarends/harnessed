import asyncio
import json
import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from harnessed import Agent
from harnessed.backends import ProcessResult, SupportsNetworkCommands
from harnessed.backends.docker import backend as docker
from harnessed.errors import NetworkUnavailable, SandboxError, SandboxTimeout
from harnessed.plugins import DockerSandbox
from harnessed.sandbox import NetworkAccess, SandboxConfig, Workspace
from harnessed.sandbox.process import ProcessOutput
from harnessed.testing import ScriptedModel

ENGINE = (
    b'{"OSType":"linux","MemoryLimit":true,"SwapLimit":true,"PidsLimit":true,"CpuCfsQuota":true}'
)
OWN_PROCESSES = "PID STAT COMMAND\n10 Ss docker-init\n11 S python3\n"


class Engine:
    def __init__(self) -> None:
        self.networks = {"none"}
        self.processes = OWN_PROCESSES
        self.failing: tuple[str, ...] = ()
        self.commands: list[tuple[str, frozenset[str]]] = []
        self.calls: list[list[str]] = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()

    async def run(self, argv, *, timeout_seconds, input=b"", max_output_bytes=1_048_576):
        self.calls.append(argv[1:])
        match argv[1:]:
            case ["network", action, *_] if action in self.failing:
                return ProcessOutput(1, b"", b"network failure")
            case ["network", "disconnect", *_, network, _]:
                self.networks.discard(network)
            case ["network", "connect", network, _]:
                self.networks.add(network)
            case ["info", *_]:
                return ProcessOutput(0, ENGINE, b"")
            case ["image", *_]:
                return ProcessOutput(0, b"null", b"")
            case ["top", *_]:
                return ProcessOutput(0, self.processes.encode(), b"")
            case ["inspect", *_]:
                return ProcessOutput(
                    0, json.dumps({name: {} for name in self.networks}).encode(), b""
                )
            case ["exec", *_]:
                return await self._exec(json.loads(input))
            case _:
                pass
        return ProcessOutput(0, b"", b"")

    async def _exec(self, request) -> ProcessOutput:
        value = None
        if request["operation"] == "run":
            self.commands.append((request["argv"][0], frozenset(self.networks)))
            self.started.set()
            await self.release.wait()
            value = {"returncode": 0, "stdout": "", "stderr": "", "timed_out": False}
        reply = {"value": value, "error": None, "error_type": None}
        return ProcessOutput(0, json.dumps(reply).encode(), b"")

    def removed(self) -> bool:
        return any(argv[0] == "rm" for argv in self.calls)


@pytest.fixture
def engine(monkeypatch) -> Engine:
    engine = Engine()
    monkeypatch.setattr(docker, "run_process", engine.run)
    return engine


@asynccontextmanager
async def running_backend(
    tmp_path: Path, *, network: NetworkAccess = NetworkAccess.NONE
) -> AsyncIterator[docker.DockerRuntime]:
    backend = docker.DockerRuntime(image="test")
    await backend.start(SandboxConfig(workspace=Workspace.copy_from(tmp_path), network=network))
    try:
        yield backend
    finally:
        await backend.aclose()


async def with_network(
    backend: docker.DockerRuntime, *argv: str, timeout_seconds: float = 5
) -> ProcessResult:
    shell = backend.shell
    assert isinstance(shell, SupportsNetworkCommands)
    return await shell.run_with_network(list(argv), cwd=Path(), timeout_seconds=timeout_seconds)


async def test_only_the_requested_command_is_connected(tmp_path, engine):
    async with running_backend(tmp_path) as backend:
        await backend.shell.run(["before"], cwd=Path(), timeout_seconds=5)
        await with_network(backend, "download")
        await backend.shell.run(["after"], cwd=Path(), timeout_seconds=5)
    offline, online = frozenset({"none"}), frozenset({"bridge"})
    assert engine.commands == [("before", offline), ("download", online), ("after", offline)]


async def test_a_connected_command_never_overlaps_with_another(tmp_path, engine):
    engine.release.clear()
    async with running_backend(tmp_path) as backend, asyncio.timeout(5):
        first = asyncio.create_task(backend.shell.run(["first"], cwd=Path(), timeout_seconds=5))
        await engine.started.wait()
        download = asyncio.create_task(with_network(backend, "download"))
        await asyncio.sleep(0)
        last = asyncio.create_task(backend.shell.run(["last"], cwd=Path(), timeout_seconds=5))
        for _ in range(10):
            await asyncio.sleep(0)
        assert [name for name, _ in engine.commands] == ["first"]
        engine.release.set()
        await asyncio.gather(first, download, last)
    assert engine.commands[1:] == [
        ("download", frozenset({"bridge"})),
        ("last", frozenset({"none"})),
    ]


async def test_waiting_for_another_command_counts_against_the_timeout(tmp_path, engine):
    engine.release.clear()
    async with running_backend(tmp_path) as backend, asyncio.timeout(5):
        first = asyncio.create_task(backend.shell.run(["first"], cwd=Path(), timeout_seconds=5))
        await engine.started.wait()
        with pytest.raises(SandboxTimeout, match="nothing ran"):
            await with_network(backend, "download", timeout_seconds=0.05)
        engine.release.set()
        await first
        await backend.shell.run(["after"], cwd=Path(), timeout_seconds=5)
    assert [name for name, _ in engine.commands] == ["first", "after"]


async def test_processes_left_running_block_network_access(tmp_path, engine):
    engine.processes = OWN_PROCESSES + "12 Z sh\n13 S node server\n"
    async with running_backend(tmp_path) as backend:
        with pytest.raises(NetworkUnavailable, match=re.escape("too: node server.")):
            await with_network(backend, "download")
        await backend.shell.run(["pkill"], cwd=Path(), timeout_seconds=5)
        engine.processes = OWN_PROCESSES + "12 Z sh\n"
        await with_network(backend, "download")
    assert [name for name, _ in engine.commands] == ["pkill", "download"]


async def test_a_failed_connection_leaves_the_sandbox_offline_and_usable(tmp_path, engine):
    async with running_backend(tmp_path) as backend:
        run = engine.run

        async def refuse(argv, **kwargs):
            if argv[1:4] == ["network", "connect", "bridge"]:
                return ProcessOutput(1, b"", b"no bridge")
            return await run(argv, **kwargs)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(docker, "run_process", refuse)
            with pytest.raises(NetworkUnavailable, match="no bridge"):
                await with_network(backend, "download")
        await backend.shell.run(["after"], cwd=Path(), timeout_seconds=5)
    assert engine.commands == [("after", frozenset({"none"}))]


async def test_a_sandbox_that_stays_connected_is_closed(tmp_path, engine):
    async with running_backend(tmp_path) as backend:
        engine.release.clear()
        download = asyncio.create_task(with_network(backend, "download"))
        await asyncio.wait_for(engine.started.wait(), timeout=5)
        engine.failing = ("disconnect",)
        engine.release.set()
        with pytest.raises(SandboxError, match="closed"):
            await asyncio.wait_for(download, timeout=5)
        assert engine.removed()
        with pytest.raises(SandboxError, match="closed"):
            _ = backend.shell


async def test_cancelling_a_connected_command_closes_the_sandbox(tmp_path, engine):
    engine.release.clear()
    async with running_backend(tmp_path) as backend:
        download = asyncio.create_task(with_network(backend, "download"))
        await asyncio.wait_for(engine.started.wait(), timeout=5)
        download.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(download, timeout=5)
        assert engine.removed()


async def test_a_sandbox_with_network_runs_the_command_directly(tmp_path, engine):
    async with running_backend(tmp_path, network=NetworkAccess.ENABLED) as backend:
        await with_network(backend, "download")
    assert "network" not in [argv[0] for argv in engine.calls]


@pytest.mark.skipif(
    os.environ.get("HARNESSED_TEST_DOCKER") != "1",
    reason="Set HARNESSED_TEST_DOCKER=1 with a running Docker daemon and pre-pulled image",
)
async def test_live_docker_connects_one_command_only(tmp_path):
    sandbox = DockerSandbox(
        image=os.environ.get("HARNESSED_SANDBOX_IMAGE", "python:3.12-slim"),
        workspace=Workspace.copy_from(tmp_path),
    )
    connect = [
        "python3",
        "-c",
        "import socket; socket.create_connection(('pypi.org', 443), 5); "
        "open('connected', 'w').close()",
    ]
    async with Agent(model=ScriptedModel([]), plugins=[sandbox]).session() as session:
        box = session.plugin(sandbox)
        shell = box.shell
        assert isinstance(shell, SupportsNetworkCommands)

        async def offline() -> bool:
            result = await shell.run(connect, cwd=Path(), timeout_seconds=10)
            return result.returncode != 0

        assert await offline()
        result = await shell.run_with_network(connect, cwd=Path(), timeout_seconds=20)
        assert result.returncode == 0, result.stderr
        assert await box.filesystem.exists(Path("connected"))
        assert await offline()
        await shell.run(
            [
                "python3",
                "-c",
                "import subprocess; subprocess.Popen(['sleep', '60'], "
                "start_new_session=True, stdout=-3, stderr=-3)",
            ],
            cwd=Path(),
            timeout_seconds=5,
        )
        with pytest.raises(NetworkUnavailable, match="sleep"):
            await shell.run_with_network(connect, cwd=Path(), timeout_seconds=20)
