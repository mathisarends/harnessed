import asyncio
import io
import json
import os
import sys
import tarfile
from pathlib import Path, PurePosixPath

import pytest
from pydantic import ValidationError

from harnessed import Agent, Approvals
from harnessed.errors import LifecycleError, NotFoundError
from harnessed.filesystem import FileStat, FilesystemBackend, search_files
from harnessed.integrations.sandbox import (
    Sandbox,
    SandboxConfig,
    SandboxError,
    SandboxLimits,
    Workspace,
)
from harnessed.integrations.sandbox.transport import Operation, Request, run_process, worker
from harnessed.integrations.sandbox.transport.worker import filesystem as worker_filesystem
from harnessed.integrations.sandbox.types import environment, workspace_path
from harnessed.integrations.sandbox.workspace import seed_archive
from harnessed.models import Decision, ToolCall
from harnessed.plugins import Filesystem, Shell
from harnessed.shell import ProcessResult, ShellBackend
from harnessed.testing import ScriptedModel
from harnessed.tools import ToolRegistry
from tests._skills import own_tools


class MemoryServices:
    def __init__(self, backend):
        self.backend = backend

    def key(self, path):
        if self.backend.closed:
            raise SandboxError("closed")
        return workspace_path(path.as_posix()).relative_to("/workspace").as_posix()

    async def run(self, argv, *, cwd, timeout_seconds):
        key = self.key(cwd)
        self.backend.calls.append({"argv": argv, "path": key})
        if argv == ["wait"]:
            self.backend.block.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await self.backend.aclose()
                raise
        return ProcessResult(7, "ran", "diagnostic")

    async def read(self, path, *, offset=0, limit=None):
        text = self.backend.files[self.key(path)].decode()
        return text[offset : None if limit is None else offset + limit]

    async def read_bytes(self, path, *, limit=None):
        return self.backend.files[self.key(path)][:limit]

    async def write(self, path, text):
        key = self.key(path)
        data = text.encode()
        if len(data) > self.backend.config.limits.max_transfer_bytes:
            raise ValueError("max_transfer_bytes")
        self.backend.files[key] = data

    async def stat(self, path):
        key = self.key(path)
        return FileStat(key, len(self.backend.files[key]), False, 1.0)

    async def exists(self, path):
        return self.key(path) in self.backend.files

    async def list(self, path):
        self.key(path)
        return [await self.stat(Path(name)) for name in self.backend.files]

    async def glob(self, pattern, *, limit=1000):
        return [Path(name) for name in self.backend.files if Path(name).match(pattern)][:limit]

    async def grep(self, query, *, pattern="**/*", limit=100):
        return await search_files(self, query, pattern=pattern, limit=limit)

    async def delete(self, path):
        del self.backend.files[self.key(path)]

    async def replace(self, path, old, new):
        text = await self.read(path)
        if not old or text.count(old) != 1:
            raise ValueError("Expected one match")
        await self.write(path, text.replace(old, new, 1))


class MemoryBackend:
    def __init__(self):
        self.files = {"example.txt": b"hello"}
        self.calls = []
        self.closed = False
        self.started = False
        self.fail = False
        self.block = asyncio.Event()
        self._services = MemoryServices(self)

    @property
    def shell(self):
        if not self.started or self.closed:
            raise SandboxError("not ready")
        return self._services

    @property
    def filesystem(self):
        if not self.started or self.closed:
            raise SandboxError("not ready")
        return self._services

    async def start(self, config):
        self.config = config
        if self.fail:
            raise SandboxError("startup failed")
        self.started = True

    async def aclose(self):
        self.closed = True


def app(sandbox):
    return Agent(
        model=ScriptedModel([]),
        approvals=Approvals(default=Decision.ASK, approver=lambda _: Decision.ALLOW),
        plugins=[sandbox, Shell(), Filesystem()],
    )


async def test_same_workspace_backend_and_explicit_binary_export(tmp_path):
    backend = MemoryBackend()
    sandbox = Sandbox(backend=lambda: backend, workspace=Workspace.copy_from(tmp_path))
    async with app(sandbox).session() as session:
        box = session.plugin(sandbox)
        files = box.filesystem
        shell = box.shell
        assert files is session.scope[FilesystemBackend]
        assert shell is session.scope[ShellBackend]
        assert files is shell
        assert await files.read(Path("example.txt"), offset=1, limit=3) == "ell"
        assert (await files.stat(Path("example.txt"))).size == 5
        await files.write(Path("new.txt"), "changed")
        result = await shell.run(["test"], cwd=Path("nested"), timeout_seconds=3)
        assert result.returncode == 7 and result.stderr == "diagnostic"
        assert backend.calls[-1]["path"] == "nested"
        backend.files["result.bin"] = b"\x00\xff\x10"
        destination = tmp_path / "out/result.bin"
        await box.export(source="result.bin", destination=destination)
        assert destination.read_bytes() == b"\x00\xff\x10"
        registry = session.scope[ToolRegistry]
        assert {d.name for d in own_tools(registry.definitions)} == {
            "run_command",
            "read_file",
            "write_file",
            "glob",
            "grep",
            "list_dir",
            "edit",
            "delete_file",
        }
        call = await registry.execute(ToolCall("run_command", {"argv": ["test"]}))
        assert call.exit_code == 7
    assert backend.closed
    with pytest.raises(SandboxError, match="closed"):
        await files.read(Path("example.txt"))


async def test_each_session_runs_its_own_sandbox_and_a_recipe_runs_none(tmp_path):
    backends = []

    def factory():
        backend = MemoryBackend()
        backends.append(backend)
        return backend

    sandbox = Sandbox(backend=factory, workspace=Workspace.copy_from(tmp_path))
    other = Sandbox(backend=factory, workspace=Workspace.copy_from(tmp_path))
    agent = app(sandbox)
    async with agent.session() as first, agent.session() as second:
        assert len(backends) == 2 and backends[0] is not backends[1]
        assert first.plugin(sandbox).filesystem is not second.plugin(sandbox).filesystem
        await first.scope[FilesystemBackend].write(Path("example.txt"), "first")
        assert await second.scope[FilesystemBackend].read(Path("example.txt")) == "hello"
        with pytest.raises(NotFoundError):
            first.plugin(other)
        with pytest.raises(LifecycleError, match=r"session\.plugin\(sandbox\)"):
            await sandbox.export(source="example.txt", destination=tmp_path / "wrong.txt")
    assert all(backend.closed for backend in backends)


async def test_failed_startup_cleans_partial_resources(tmp_path, caplog):
    backend = MemoryBackend()
    backend.fail = True
    sandbox = Sandbox(backend=lambda: backend, workspace=Workspace.copy_from(tmp_path))
    with pytest.raises(SandboxError, match="startup failed"):
        async with app(sandbox).session():
            pytest.fail("session should not open")
    assert backend.closed
    assert "interrupted sandbox startup" not in caplog.text


async def test_cancelled_startup_drains_and_cleans_partial_resources(tmp_path):
    class StartingBackend(MemoryBackend):
        async def start(self, config):
            self.block.set()
            await asyncio.Event().wait()

    backend = StartingBackend()
    sandbox = Sandbox(backend=lambda: backend, workspace=Workspace.copy_from(tmp_path))

    async def open_session():
        async with app(sandbox).session():
            pytest.fail("Startup should have been cancelled")

    opening = asyncio.create_task(open_session())
    await backend.block.wait()
    opening.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(opening, timeout=5)
    assert backend.closed


@pytest.mark.parametrize("cleanup_failure", [False, True])
async def test_startup_timeout_preserves_timeout_error_and_drains_start(
    tmp_path, caplog, cleanup_failure
):
    drained = asyncio.Event()

    class StartingBackend(MemoryBackend):
        async def start(self, config):
            try:
                await asyncio.Event().wait()
            finally:
                drained.set()
                if cleanup_failure:
                    raise RuntimeError("startup cleanup failed")

    backend = StartingBackend()
    sandbox = Sandbox(
        backend=lambda: backend,
        workspace=Workspace.copy_from(tmp_path),
        startup_timeout_seconds=0.02,
    )
    with pytest.raises(TimeoutError):
        async with app(sandbox).session():
            pytest.fail("Startup exceeded its deadline")
    assert drained.is_set()
    assert backend.closed
    assert ("RuntimeError: startup cleanup failed" in caplog.text) is cleanup_failure


async def test_a_cancelled_command_closes_the_sandbox(tmp_path):
    backend = MemoryBackend()
    sandbox = Sandbox(backend=lambda: backend, workspace=Workspace.copy_from(tmp_path))
    async with app(sandbox).session() as session:
        shell = session.scope[ShellBackend]
        pending = asyncio.create_task(shell.run(["wait"], cwd=Path(), timeout_seconds=10))
        await backend.block.wait()
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(pending, timeout=5)
        assert backend.closed
        with pytest.raises(SandboxError, match="closed"):
            await shell.run(["test"], cwd=Path(), timeout_seconds=1)


@pytest.mark.parametrize(
    "path", ["../secret", "/etc/passwd", "C:/secret", "a\\b", "a/../b", "a\x00b"]
)
def test_portable_paths_reject_escape_and_host_syntax(path):
    with pytest.raises(ValueError):
        workspace_path(path)
    assert workspace_path("nested/file.txt") == PurePosixPath("/workspace/nested/file.txt")


async def test_rejected_path_and_oversized_writes_never_reach_backend(tmp_path):
    backend = MemoryBackend()
    sandbox = Sandbox(
        backend=lambda: backend,
        workspace=Workspace.copy_from(tmp_path),
        limits=SandboxLimits(max_transfer_bytes=256),
    )
    async with app(sandbox).session() as session:
        files = session.scope[FilesystemBackend]
        with pytest.raises(ValueError):
            await files.read(Path("../secret"))
        with pytest.raises(ValueError, match="max_transfer_bytes"):
            await files.write(Path("large"), "ä" * 129)
        assert backend.calls == []


def test_workspace_copy_excludes_files_and_bounds_archive(tmp_path):
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested/a.bin").write_bytes(b"\xff\x00")
    (tmp_path / ".env").write_text("SECRET=yes")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git/config").write_text("private")
    data = seed_archive(Workspace.copy_from(tmp_path), 65_536)
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        assert archive.getnames() == ["nested", "nested/a.bin"]
        assert archive.extractfile("nested/a.bin").read() == b"\xff\x00"
    with pytest.raises(SandboxError, match="exceeds"):
        seed_archive(Workspace.copy_from(tmp_path), 256)


def test_workspace_copy_rejects_symlinks(tmp_path):
    target = tmp_path / "file.txt"
    target.write_text("content")
    try:
        (tmp_path / "link").symlink_to(target)
    except OSError:
        pytest.skip("Host does not permit symlinks")
    with pytest.raises(SandboxError, match="links"):
        seed_archive(Workspace.copy_from(tmp_path), 65_536)


def test_config_and_environment_are_explicit(tmp_path, monkeypatch):
    monkeypatch.setenv("HOST_SECRET", "must not leak")
    assert "HOST_SECRET" not in environment({})
    assert environment({"EXPLICIT": "value"})["EXPLICIT"] == "value"
    assert environment({})["PATH"].split(":")[-1] == "/tmp/.local/bin"
    assert environment({"HOME": "/home/agent"})["GOBIN"] == "/home/agent/.local/bin"
    assert environment({"PATH": "/opt/bin"})["PATH"] == "/opt/bin"
    with pytest.raises(ValueError):
        environment({"BAD=KEY": "value"})
    with pytest.raises(ValidationError):
        SandboxConfig(workspace=Workspace.copy_from(tmp_path), limits=SandboxLimits(cpus=0))
    assert Request(Operation.READ).version == 2


def test_config_environment_is_a_read_only_copy(tmp_path):
    variables = {"EXPLICIT": "value"}
    config = SandboxConfig(workspace=Workspace.copy_from(tmp_path), env=variables)
    variables["LATER"] = "value"

    assert config.env == {"EXPLICIT": "value"}
    with pytest.raises(TypeError):
        config.env["LATER"] = "value"
    assert SandboxConfig.model_validate_json(config.model_dump_json()) == config


@pytest.mark.parametrize(
    "path,pattern,expected",
    [
        ("a.txt", "*", True),
        ("nested/a.txt", "*", False),
        ("a.txt", "**/*.txt", True),
        ("nested/a.txt", "**/*.txt", True),
        ("nested/a.bin", "**/*.txt", False),
    ],
)
@pytest.mark.skipif(os.name == "nt", reason="Worker glob uses POSIX descriptor-relative traversal")
def test_recursive_globs_match_whole_relative_paths(tmp_path, monkeypatch, path, pattern, expected):
    target = tmp_path / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("content")
    original_open = os.open

    def open_workspace(path, flags, *args, **kwargs):
        return original_open(tmp_path if path == "/workspace" else path, flags, *args, **kwargs)

    monkeypatch.setattr(worker_filesystem.os, "open", open_workspace)
    reply = json.loads(
        worker.response(json.dumps({"operation": "glob", "path": pattern, "limit": 100}))
    )
    assert reply["error"] is None
    assert (path in reply["value"]) is expected


async def test_host_launcher_bounds_output_and_deadline():
    with pytest.raises(SandboxError, match="capture limit"):
        await run_process(
            [sys.executable, "-c", "print('x' * 10000)"], timeout_seconds=3, max_output_bytes=256
        )
    with pytest.raises(TimeoutError):
        await run_process(
            [sys.executable, "-c", "import time; time.sleep(10)"], timeout_seconds=0.1
        )
    with pytest.raises(SandboxError, match="unavailable"):
        await run_process(["harnessed-missing-sandbox-executable"], timeout_seconds=1)


@pytest.mark.skipif(os.name == "nt", reason="Worker uses Linux openat and process groups")
async def test_worker_file_paths_and_shell_descendants(tmp_path, monkeypatch):
    original_open = os.open

    def open_workspace(path, flags, *args, **kwargs):
        return original_open(tmp_path if path == "/workspace" else path, flags, *args, **kwargs)

    monkeypatch.setattr(worker_filesystem.os, "open", open_workspace)

    def response(operation: Operation, **arguments: object) -> dict[str, object]:
        return json.loads(worker.response(json.dumps({"operation": operation, **arguments})))

    assert (
        response(Operation.WRITE, path="nested/test.txt", text="\u00e4\U0001f600value")["error"]
        is None
    )
    assert response(Operation.READ, path="nested/test.txt", offset=1, limit=1) == {
        "value": "\U0001f600",
        "error": None,
        "error_type": None,
    }
    (tmp_path / "outside").symlink_to(tmp_path.parent, target_is_directory=True)
    assert response(Operation.READ, path="outside/secret")["error"] is not None
    (tmp_path / "file-link").symlink_to(tmp_path / "nested/test.txt")
    assert response(Operation.READ, path="file-link")["error"] is not None
    assert not (tmp_path.parent / "secret").exists()
