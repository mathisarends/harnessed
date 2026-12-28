import asyncio
import json
import os
import sys
from pathlib import Path
from typing import NamedTuple

import pytest

from harnessed import Agent, Plugin
from harnessed.errors import SandboxTimeout
from harnessed.integrations import bubblewrap, docker
from harnessed.integrations.docker import lease
from harnessed.integrations.sandbox import (
    SandboxConfig,
    SandboxError,
    SandboxLimits,
    Workspace,
)
from harnessed.integrations.sandbox.cgroup import verify_limits
from harnessed.integrations.sandbox.transport import ProcessOutput
from harnessed.models import FilesystemExecutionProvider, ShellExecutionProvider
from harnessed.plugins import FileTools, ShellTools
from harnessed.testing import ScriptedModel
from harnessed.workspace import Blob, Directory, JsonLines, Mount, Scratch

ENGINE = json.dumps(
    {
        "OSType": "linux",
        "MemoryLimit": True,
        "SwapLimit": True,
        "PidsLimit": True,
        "CpuCfsQuota": True,
    }
).encode()


async def test_managed_sandbox_validates_identity_and_never_reseeds(monkeypatch, tmp_path):
    calls = []
    container_id = "1" * 64
    labels = {}
    state = {"Running": True, "StartedAt": "initial"}
    replies = []
    metadata = {"Id": container_id, "State": state, "Config": {"Labels": labels}}

    async def run(argv, *, timeout_seconds, input=b"", **kwargs):
        calls.append(argv[1])
        output = b""
        match argv[1]:
            case "info":
                output = ENGINE
            case "image":
                output = b"null"
            case "create":
                key, value = argv[argv.index("--label") + 1].split("=", 1)
                labels[key] = value
            case "exec":
                assert json.loads(input)["operation"] == "import"
                output = b'{"value":null,"error":null,"error_type":null}'
            case "container":
                output = json.dumps(metadata).encode()
            case "rm":
                assert argv[-1] == container_id
        return ProcessOutput(0, output, b"")

    class Channel:
        async def start(self, argv, **kwargs):
            assert argv[3] == container_id and "--exclusive" in argv
            replies.append("open")

        async def disconnect(self):
            replies.append("disconnect")

    monkeypatch.setattr(docker, "run_process", run)
    monkeypatch.setattr(lease, "WorkerProcess", Channel)
    recipe = docker.DockerSandbox(image="image", workspace=Workspace.copy_from(tmp_path))
    ref = await recipe.create()
    async with recipe.connect(ref) as sandbox:
        assert sandbox.ref == ref
    assert calls.count("create") == calls.count("exec") == 1
    assert "rm" not in calls
    assert replies == ["open", "disconnect"]
    with pytest.raises(SandboxError, match="configuration"):
        async with docker.DockerSandbox(image="different").connect(ref):
            pytest.fail("A changed configuration must not silently reuse the container")
    state["StartedAt"] = "restart"
    with pytest.raises(SandboxError, match="restarted"):
        async with recipe.connect(ref):
            pytest.fail("A fresh tmpfs cannot stand in for the previous workspace")
    labels.clear()
    with pytest.raises(SandboxError, match="managed"):
        await recipe.remove(ref)
    assert "rm" not in calls
    assert replies == ["open", "disconnect"]


@pytest.mark.parametrize(
    ("readonly", "mount_flags", "operation"),
    [
        (None, [], "import"),
        (True, [(True, True)], "stat"),
        (False, [(False, True)], "stat"),
    ],
)
async def test_docker_configuration_and_partial_startup_cleanup(
    tmp_path, monkeypatch, readonly, mount_flags, operation
):
    calls = []

    async def run(argv, *, timeout_seconds, input=b"", max_output_bytes=1_048_576):
        calls.append((argv, input))
        if "info" in argv:
            return ProcessOutput(0, ENGINE, b"")
        if "image" in argv:
            return ProcessOutput(0, b"null", b"")
        if "exec" in argv:
            request = json.loads(input)
            if request["operation"] == "stat":
                value = {"path": ".", "size": 0, "is_dir": True, "modified": 1.0}
                return ProcessOutput(
                    0, json.dumps({"value": value, "error": None, "error_type": None}).encode(), b""
                )
            return ProcessOutput(0, b'{"value":null,"error":null,"error_type":null}', b"")
        return ProcessOutput(0, b"container", b"")

    monkeypatch.setattr(docker, "run_process", run)
    workspace = (
        Workspace.copy_from(tmp_path)
        if readonly is None
        else Workspace.mount(tmp_path, readonly=readonly)
    )
    backend = docker.DockerRuntime(
        image="python:3.12-slim", commands=docker.DockerCommands(runtime="runsc")
    )
    with pytest.raises(SandboxError, match="not ready"):
        _ = backend.shell
    with pytest.raises(SandboxError, match="not ready"):
        _ = backend.filesystem
    await backend.start(SandboxConfig(workspace=workspace, env={"EXPLICIT": "value"}))
    assert_execution_environment(backend, "DockerBackend")
    create = next(argv for argv, _ in calls if "create" in argv)
    for name in [
        "--read-only",
        "--init",
        "--cap-drop",
        "--security-opt",
        "--pids-limit",
        "--memory",
        "--memory-swap",
        "--cpus",
    ]:
        assert name in create
    assert create[create.index("--network") + 1] == "none"
    assert create[create.index("--user") + 1] == "65532:65532"
    assert create[create.index("--runtime") + 1] == "runsc"
    assert create[create.index("--pull") + 1] == "never"
    assert "EXPLICIT=value" in create
    assert not any("docker.sock" in value for value in create)
    temporary = [create[index + 1] for index, arg in enumerate(create) if arg == "--tmpfs"]
    assert temporary and all(",exec," in options for options in temporary)
    mounts = [create[index + 1] for index, arg in enumerate(create) if arg == "--mount"]
    assert [(",readonly" in mount, "bind-recursive=disabled" in mount) for mount in mounts] == (
        mount_flags
    )
    request = json.loads(next(payload for argv, payload in calls if "exec" in argv))
    assert request["operation"] == operation
    await backend.aclose()
    await backend.aclose()
    assert sum("rm" in call for call, _ in calls) == 1
    with pytest.raises(SandboxError, match="closed"):
        await backend.shell.run(["test"], cwd=Path(), timeout_seconds=1)


async def test_failed_docker_setup_removes_named_container(tmp_path, monkeypatch):
    calls = []

    async def run(argv, *, timeout_seconds, **kwargs):
        calls.append(argv)
        if "info" in argv:
            return ProcessOutput(0, ENGINE, b"")
        if "image" in argv:
            return ProcessOutput(0, b"null", b"")
        if "start" in argv:
            return ProcessOutput(1, b"", b"runtime unavailable")
        return ProcessOutput(0, b"container", b"")

    monkeypatch.setattr(docker, "run_process", run)
    sandbox = docker.DockerSandbox(
        image="python:3.12-slim", workspace=Workspace.copy_from(tmp_path)
    )
    with pytest.raises(SandboxError, match="runtime unavailable"):
        async with Agent(model=ScriptedModel([]), plugins=[sandbox]).session():
            pytest.fail("Should fail closed")
    assert calls[-1][1:4] == ["rm", "--force", "--volumes"]


@pytest.mark.parametrize("unsafe", ["limits", "volumes"])
async def test_docker_rejects_missing_limits_and_automatic_volumes(tmp_path, monkeypatch, unsafe):
    calls = []

    async def run(argv, *, timeout_seconds, **kwargs):
        calls.append(argv)
        if "info" in argv:
            data = json.loads(ENGINE)
            if unsafe == "limits":
                data["MemoryLimit"] = False
            return ProcessOutput(0, json.dumps(data).encode(), b"")
        return ProcessOutput(0, b'{"/unbounded-volume":{}}', b"")

    monkeypatch.setattr(docker, "run_process", run)
    sandbox = docker.DockerSandbox(image="test", workspace=Workspace.copy_from(tmp_path))
    with pytest.raises(SandboxError, match=r"limits|volumes"):
        async with Agent(model=ScriptedModel([]), plugins=[sandbox]).session():
            pytest.fail("Unsafe runtime should not start")
    assert not any("create" in argv for argv in calls)


async def test_docker_transport_cancellation_destroys_container(tmp_path, monkeypatch):
    started = asyncio.Event()
    calls = []

    async def run(argv, *, timeout_seconds, **kwargs):
        calls.append(argv)
        if "exec" in argv:
            started.set()
            await asyncio.Event().wait()
        if "info" in argv:
            return ProcessOutput(0, ENGINE, b"")
        if "image" in argv:
            return ProcessOutput(0, b"null", b"")
        return ProcessOutput(0, b"", b"")

    monkeypatch.setattr(docker, "run_process", run)
    backend = docker.DockerRuntime(image="python:3.12-slim")
    task = asyncio.create_task(
        backend.start(SandboxConfig(workspace=Workspace.copy_from(tmp_path)))
    )
    await asyncio.wait_for(started.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=5)
    assert "rm" in calls[-1]


@pytest.mark.parametrize("failure", ["protocol", "daemon", "pipe"])
async def test_docker_typed_services_handle_connection_loss_without_replaying(
    tmp_path, monkeypatch, failure
):
    calls = []

    async def run(argv, *, timeout_seconds, input=b"", **kwargs):
        calls.append(argv)
        if "info" in argv:
            return ProcessOutput(0, ENGINE, b"")
        if "image" in argv:
            return ProcessOutput(0, b"null", b"")
        if "exec" in argv:
            operation = json.loads(input)["operation"]
            if operation == "import":
                return ProcessOutput(0, b'{"value":null,"error":null,"error_type":null}', b"")
            if failure == "pipe":
                raise BrokenPipeError("connection interrupted")
            if failure == "daemon":
                return ProcessOutput(125, b"", b"daemon unavailable")
            return ProcessOutput(0, b"invalid protocol response", b"")
        return ProcessOutput(0, b"", b"")

    monkeypatch.setattr(docker, "run_process", run)
    backend = docker.DockerRuntime(image="test")
    await backend.start(SandboxConfig(workspace=Workspace.copy_from(tmp_path)))
    shell = backend.shell
    filesystem = backend.filesystem
    with pytest.raises(SandboxError):
        await shell.run(["possibly-mutating-command"], cwd=Path(), timeout_seconds=1)
    assert sum("exec" in argv for argv in calls) == 2
    assert sum("rm" in argv for argv in calls) == 1
    with pytest.raises(SandboxError, match="closed"):
        await filesystem.read(Path("file.txt"))
    with pytest.raises(SandboxError, match="closed"):
        _ = backend.shell
    assert sum("exec" in argv for argv in calls) == 2


class StartingDocker(NamedTuple):
    backend: docker.DockerRuntime
    starting: asyncio.Task[None]
    ready: asyncio.Event


async def start_docker_until_worker(
    tmp_path, monkeypatch, *, runtime=docker.DockerRuntime
) -> StartingDocker:
    reached_worker = asyncio.Event()
    ready = asyncio.Event()

    async def run(argv, *, timeout_seconds, **kwargs):
        if "info" in argv:
            return ProcessOutput(0, ENGINE, b"")
        if "image" in argv:
            return ProcessOutput(0, b"null", b"")
        if "exec" in argv:
            reached_worker.set()
            await ready.wait()
            return ProcessOutput(0, b'{"value":null,"error":null,"error_type":null}', b"")
        return ProcessOutput(0, b"", b"")

    monkeypatch.setattr(docker, "run_process", run)
    backend = runtime(image="test")
    starting = asyncio.create_task(
        backend.start(SandboxConfig(workspace=Workspace.copy_from(tmp_path)))
    )
    await asyncio.wait_for(reached_worker.wait(), timeout=5)
    with pytest.raises(SandboxError, match="not ready"):
        _ = backend.shell
    with pytest.raises(SandboxError, match="not ready"):
        _ = backend.filesystem
    return StartingDocker(backend, starting, ready)


async def test_docker_publishes_services_after_readiness(tmp_path, monkeypatch):
    docker_start = await start_docker_until_worker(tmp_path, monkeypatch)
    docker_start.ready.set()
    await asyncio.wait_for(docker_start.starting, timeout=5)
    assert docker_start.backend.shell is docker_start.backend.filesystem
    await docker_start.backend.aclose()


async def test_custom_runtime_keeps_a_distinct_approval_target(tmp_path, monkeypatch):
    class ProjectRuntime(docker.DockerRuntime):
        pass

    job = await start_docker_until_worker(tmp_path, monkeypatch, runtime=ProjectRuntime)
    job.ready.set()
    await asyncio.wait_for(job.starting, timeout=5)
    assert_execution_environment(job.backend, "ProjectRuntime")
    await job.backend.aclose()


async def test_docker_closed_during_startup_cannot_reopen(tmp_path, monkeypatch):
    docker_start = await start_docker_until_worker(tmp_path, monkeypatch)
    await docker_start.backend.aclose()
    docker_start.ready.set()
    with pytest.raises(SandboxError, match="stopped during startup"):
        await asyncio.wait_for(docker_start.starting, timeout=5)
    with pytest.raises(SandboxError, match="closed"):
        _ = docker_start.backend.filesystem


def assert_execution_environment(
    backend: docker.DockerRuntime | bubblewrap.BubblewrapRuntime, expected: str
) -> None:
    shell = backend.shell
    files = backend.filesystem
    assert isinstance(shell, ShellExecutionProvider)
    assert isinstance(files, FilesystemExecutionProvider)
    assert shell.shell_execution(Path()).environment == expected
    assert files.filesystem_execution().environment == expected


class BubblewrapHost(NamedTuple):
    calls: list[list[str]]
    verified: list[str]


@pytest.fixture
def bubblewrap_host(monkeypatch) -> BubblewrapHost:
    host = BubblewrapHost([], [])

    class Channel:
        async def start(self, argv, *, timeout_seconds, maximum):
            host.calls.append(argv)

        async def request(self, request, *, timeout_seconds, maximum):
            if request.operation != "import":
                raise BrokenPipeError("worker exited")
            return ProcessOutput(0, b'{"value":null,"error":null,"error_type":null}', b"")

        async def aclose(self):
            host.calls.append(["channel closed"])

    async def run(argv, *, timeout_seconds):
        host.calls.append(argv)
        return ProcessOutput(0, b"/user.slice/test.scope\n", b"")

    monkeypatch.setattr(bubblewrap, "WorkerProcess", Channel)
    monkeypatch.setattr(bubblewrap, "run_process", run)
    monkeypatch.setattr(
        bubblewrap, "verify_limits", lambda group, limits: host.verified.append(group)
    )
    return host


def assert_bubblewrap_killed_and_disconnected(host: BubblewrapHost) -> None:
    assert any("kill" in call and "--signal=KILL" in call for call in host.calls)
    assert host.calls[-1] == ["channel closed"]


@pytest.mark.skipif(sys.platform != "linux", reason="Bubblewrap command composition requires Linux")
async def test_bubblewrap_command_uses_namespaces_and_verified_resource_controls(
    tmp_path, bubblewrap_host
):
    backend = bubblewrap.BubblewrapRuntime(rootfs=tmp_path)
    await backend.start(SandboxConfig(workspace=Workspace.copy_from(tmp_path)))
    assert_execution_environment(backend, "BubblewrapBackend")
    argv = bubblewrap_host.calls[0]
    for option in [
        "--unshare-user",
        "--unshare-pid",
        "--unshare-net",
        "--unshare-cgroup",
        "--new-session",
        "--die-with-parent",
        "--clearenv",
        "--cap-drop",
    ]:
        assert option in argv
    assert "--share-net" not in argv
    assert "--property=MemoryMax=512M" in argv
    sizes = [argv[i + 1] for i, arg in enumerate(argv) if arg == "--size"]
    assert sizes == ["67108864", "134217728"]
    assert "--property=CPUQuota=100%" in argv
    assert "--property=TasksMax=128" in argv
    assert bubblewrap_host.verified == ["/user.slice/test.scope"]
    await backend.aclose()
    await backend.aclose()
    assert_bubblewrap_killed_and_disconnected(bubblewrap_host)


@pytest.mark.skipif(sys.platform != "linux", reason="Bubblewrap command composition requires Linux")
async def test_bubblewrap_lost_worker_closes_the_filesystem(tmp_path, bubblewrap_host):
    backend = bubblewrap.BubblewrapRuntime(rootfs=tmp_path)
    await backend.start(SandboxConfig(workspace=Workspace.copy_from(tmp_path)))
    assert bubblewrap_host.verified == ["/user.slice/test.scope"]
    filesystem = backend.filesystem
    with pytest.raises(SandboxError, match="connection was lost"):
        await filesystem.read(Path("file.txt"))
    with pytest.raises(SandboxError, match="closed"):
        await filesystem.read(Path("file.txt"))
    await backend.aclose()
    await backend.aclose()
    assert_bubblewrap_killed_and_disconnected(bubblewrap_host)


def test_bubblewrap_cgroup_limits_must_actually_be_effective(tmp_path):
    group = tmp_path / "user.slice/test.scope"
    group.mkdir(parents=True)
    for name, value in {
        "memory.max": "536870912",
        "memory.swap.max": "0",
        "pids.max": "128",
        "cpu.max": "100000 100000",
    }.items():
        (group / name).write_text(value)
    verify_limits("/user.slice/test.scope", SandboxLimits(), cgroup_root=tmp_path)
    for name in ("memory.max", "memory.swap.max", "pids.max", "cpu.max"):
        original = (group / name).read_text()
        (group / name).write_text("max 100000" if name == "cpu.max" else "max")
        with pytest.raises(SandboxError, match="enforced"):
            verify_limits("/user.slice/test.scope", SandboxLimits(), cgroup_root=tmp_path)
        (group / name).write_text(original)
    with pytest.raises(SandboxError, match="control group"):
        verify_limits("/", SandboxLimits(), cgroup_root=tmp_path)


@pytest.mark.skipif(sys.platform == "linux", reason="Non-Linux platform check")
async def test_bubblewrap_fails_closed_on_unsupported_platform(tmp_path):
    sandbox = bubblewrap.BubblewrapSandbox(rootfs=tmp_path, workspace=Workspace.copy_from(tmp_path))
    with pytest.raises(SandboxError, match="requires Linux"):
        async with Agent(model=ScriptedModel([]), plugins=[sandbox]).session():
            pytest.fail("Should fail closed")


@pytest.mark.skipif(
    os.environ.get("HARNESSED_TEST_DOCKER") != "1",
    reason="Set HARNESSED_TEST_DOCKER=1 with a running Docker daemon and pre-pulled image",
)
async def test_live_docker_plugin_workspace_is_shared_by_the_shell_and_filesystem(tmp_path):
    class Inputs(Plugin):
        def workspace(self):
            return Directory(
                Mount("research", Directory(Mount("rows.jsonl", JsonLines([{"count": 2}])))),
                Mount("image.png", Blob(b"\x00\xff")),
                Mount("scratch", Scratch()),
            )

    sandbox = docker.DockerSandbox(
        image=os.environ.get("HARNESSED_SANDBOX_IMAGE", "python:3.12-slim")
    )
    agent = Agent(model=ScriptedModel([]), plugins=[Inputs(), sandbox, FileTools(), ShellTools()])
    async with agent.session() as session:
        box = session.plugin(sandbox)
        result = await box.shell.run(
            [
                "python3",
                "-c",
                "import json, pathlib\n"
                "count = json.loads(pathlib.Path('research/rows.jsonl').read_text())['count']\n"
                "data = pathlib.Path('image.png').read_bytes()\n"
                "pathlib.Path('scratch/result.bin').write_bytes(data * count)",
            ],
            cwd=Path(),
            timeout_seconds=5,
        )
        assert result.returncode == 0, result.stderr
        assert await box.filesystem.read_bytes(Path("scratch/result.bin")) == b"\x00\xff" * 2
        await box.export(source="scratch/result.bin", destination=tmp_path / "result.bin")
    assert (tmp_path / "result.bin").read_bytes() == b"\x00\xff" * 2


@pytest.mark.skipif(
    os.environ.get("HARNESSED_TEST_DOCKER") != "1",
    reason="Set HARNESSED_TEST_DOCKER=1 with a running Docker daemon and pre-pulled image",
)
async def test_live_docker_shell_and_filesystem_share_isolation(tmp_path):
    await exercise_live_sandbox(
        docker.DockerSandbox(
            image=os.environ.get("HARNESSED_SANDBOX_IMAGE", "python:3.12-slim"),
            workspace=Workspace.copy_from(tmp_path),
        ),
        tmp_path,
    )
    assert (tmp_path / "export.bin").read_bytes() == b"\x00\xff"


@pytest.mark.skipif(
    os.environ.get("HARNESSED_TEST_DOCKER") != "1",
    reason="Requires a running Docker daemon and a pre-pulled image",
)
async def test_live_docker_batched_search_and_transfer_failures(tmp_path, monkeypatch):
    sandbox = docker.DockerSandbox(
        image=os.environ.get("HARNESSED_SANDBOX_IMAGE", "python:3.12-slim"),
        workspace=Workspace.copy_from(tmp_path),
        limits=SandboxLimits(max_transfer_bytes=16_384),
    )
    agent = Agent(model=ScriptedModel([]), plugins=[sandbox])
    async with agent.session() as session:
        box = session.plugin(sandbox)
        created = await box.shell.run(
            [
                "python3",
                "-c",
                "from pathlib import Path\n"
                "Path('many').mkdir()\n"
                "for number in range(1000):\n"
                "    Path(f'many/{number:04}.txt').write_text('no matches')\n"
                "Path('large.txt').write_text('x' * 20000)\n"
                "Path('binary.bin').write_bytes(b'\\xff')\n",
            ],
            cwd=Path(),
            timeout_seconds=10,
        )
        assert created.returncode == 0
        original_run = docker.run_process
        calls = []

        async def counted(argv, **kwargs):
            calls.append(argv)
            return await original_run(argv, **kwargs)

        monkeypatch.setattr(docker, "run_process", counted)
        files = box.filesystem
        result = await files.grep("needle", pattern="many/*.txt")
        assert result.matches == () and result.scanned_files == 1000 and result.notes == ()
        assert len(calls) == 1 and calls[0][1] == "exec"
        with pytest.raises(ValueError, match="max_transfer_bytes"):
            await files.read(Path("large.txt"), limit=20000)
        assert await files.read(Path("large.txt"), limit=1000) == "x" * 1000
        with pytest.raises(UnicodeError):
            await files.read(Path("binary.bin"))
        assert (await files.grep("needle", pattern="*")).scanned_files == 1


@pytest.mark.skipif(
    not os.environ.get("HARNESSED_BWRAP_ROOTFS"),
    reason="Set HARNESSED_BWRAP_ROOTFS to a prepared Linux rootfs",
)
async def test_live_bubblewrap_shell_and_filesystem_share_isolation(tmp_path):
    await exercise_live_sandbox(
        bubblewrap.BubblewrapSandbox(
            rootfs=os.environ["HARNESSED_BWRAP_ROOTFS"],
            workspace=Workspace.copy_from(tmp_path),
        ),
        tmp_path,
    )
    assert (tmp_path / "export.bin").read_bytes() == b"\x00\xff"


async def exercise_live_sandbox(sandbox, tmp_path):
    (tmp_path / "input.txt").write_text("source", encoding="utf-8")
    agent = Agent(
        model=ScriptedModel([]),
        plugins=[sandbox, FileTools(), ShellTools()],
    )
    async with agent.session() as session:
        box = session.plugin(sandbox)
        files = box.filesystem
        shell = box.shell
        await files.write(Path("nested/data.txt"), "ä😀")
        assert await files.read(Path("nested/data.txt"), offset=1, limit=1) == "😀"
        result = await shell.run(
            [
                "python3",
                "-c",
                "from pathlib import Path; print(Path('input.txt').read_text()); "
                "Path('output.bin').write_bytes(b'\\x00\\xff')",
            ],
            cwd=Path(),
            timeout_seconds=5,
        )
        assert result.returncode == 0 and result.stdout.strip() == "source"
        installed = await shell.run(
            [
                "sh",
                "-c",
                "mkdir -p ~/.local/bin && printf '#!/bin/sh\\necho installed' > ~/.local/bin/tool "
                "&& chmod +x ~/.local/bin/tool",
            ],
            cwd=Path(),
            timeout_seconds=5,
        )
        assert installed.returncode == 0
        with pytest.raises(SandboxTimeout):
            await shell.run(["sleep", "30"], cwd=Path(), timeout_seconds=1)
        result = await shell.run(["tool"], cwd=Path(), timeout_seconds=5)
        assert result.stdout.strip() == "installed"
        await box.export(source="output.bin", destination=tmp_path / "export.bin")
        assert (tmp_path / "export.bin").read_bytes() == b"\x00\xff"
        assert await files.read_bytes(Path("output.bin"), limit=1) == b"\x00"
        with pytest.raises(UnicodeError):
            await files.read(Path("output.bin"))
        search = await files.grep("source", pattern="*")
        assert search.matches == ("input.txt:1: source",)
        assert search.scanned_files == 1
        assert not (tmp_path / "output.bin").exists()
        with pytest.raises(ValueError):
            await files.read(Path("../outside"))
        result = await shell.run(
            ["python3", "-c", "import socket; socket.create_connection(('1.1.1.1', 443), .5)"],
            cwd=Path(),
            timeout_seconds=3,
        )
        assert result.returncode != 0
