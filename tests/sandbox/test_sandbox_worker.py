import asyncio
import json
import os
import sys
from collections.abc import AsyncIterator
from contextlib import aclosing, asynccontextmanager, contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from harnessed.backends import LocalFilesystem, search_files
from harnessed.errors import SandboxTimeout
from harnessed.plugins import CustomWorkspace, FileTools
from harnessed.sandbox import SandboxConfig, SandboxLimits, Workspace, worker
from harnessed.sandbox.client import WorkerClient
from harnessed.sandbox.process import ProcessOutput, QueueTimeout, WorkerProcess, encode
from harnessed.sandbox.worker import (
    Operation,
    Request,
    filesystem as worker_filesystem,
    runtime as worker_runtime,
)
from harnessed.testing import mount_plugin

_REQUEST_TIMEOUT_SECONDS = 0.02
_WATCHDOG_SECONDS = 0.5


@pytest.fixture
def worker_files(tmp_path, monkeypatch):
    @contextmanager
    def opened(path, *, directory=False):
        assert not directory
        with (tmp_path / path).open("rb") as stream:
            yield stream.fileno()

    monkeypatch.setattr(worker_filesystem, "opened", opened)
    monkeypatch.setattr(worker_runtime, "sys", SimpleNamespace(platform="linux"))
    # smelt: ignore-next[tests/private-access] -- os.fwalk with dir_fd exists only on POSIX hosts.
    monkeypatch.setattr(
        worker_filesystem,
        "_matches",
        lambda pattern, limit: [
            path.relative_to(tmp_path).as_posix() for path in sorted(tmp_path.glob(pattern))
        ][:limit],
    )

    def metadata(path):
        entry = tmp_path / path
        info = entry.stat()
        return {
            "path": path,
            "size": info.st_size,
            "is_dir": entry.is_dir(),
            "modified": info.st_mtime,
        }

    monkeypatch.setattr(worker_filesystem, "metadata", metadata)

    class Transport:
        def __init__(self):
            self.closed = False
            self.calls = []

        async def exchange(self, request, *, timeout_seconds, max_output_bytes):
            self.calls.append(request)
            reply = worker.response(encode(request).decode()).encode()
            return ProcessOutput(0, reply, b"")

        async def aclose(self):
            self.closed = True

    transport = Transport()
    config = SandboxConfig(
        workspace=Workspace.mount(tmp_path), limits=SandboxLimits(max_transfer_bytes=256)
    )
    return WorkerClient(transport, config)


def test_worker_describes_its_guest_workspace_and_network(worker_files):
    shell = worker_files.shell_execution(Path("reports"))
    assert shell.working_directory == "/workspace/reports"
    assert shell.network == "none"
    files = worker_files.filesystem_execution()
    assert files.workspace_root == "/workspace"
    assert files.workspace_readonly is True


def test_worker_rejects_the_old_timeout_protocol_before_decoding_fields():
    payload = json.dumps({"operation": "run", "version": 1, "timeout": 1})
    reply = json.loads(worker.response(payload))

    assert reply == {
        "value": None,
        "error": "Unsupported sandbox protocol version",
        "error_type": "ValueError",
    }


@pytest.mark.parametrize(
    ("old", "error"),
    [
        pytest.param("aa", "found 2 or more", id="overlapping"),
        pytest.param("b", "found 0", id="missing"),
        pytest.param("", "must not be empty", id="empty"),
    ],
)
async def test_worker_rejects_invalid_edits_before_writing(tmp_path, worker_files, old, error):
    path = tmp_path / "example.txt"
    path.write_bytes(b"aaa")
    with pytest.raises(ValueError, match=error):
        await worker_files.replace(path.name, old, "-")
    assert path.read_bytes() == b"aaa"


async def test_local_and_remote_invalid_utf8_use_unicode_error_contract(tmp_path, worker_files):
    (tmp_path / "binary.bin").write_bytes(b"\xff")
    for files in (LocalFilesystem(tmp_path), worker_files):
        with pytest.raises(UnicodeError):
            await files.read(Path("binary.bin"))
        assert await files.read_bytes(Path("binary.bin")) == b"\xff"
    assert not worker_files.transport.closed


async def test_grep_skips_invalid_utf8_and_still_searches_later_text_files(tmp_path, worker_files):
    (tmp_path / "a.bin").write_bytes(b"\xff")
    (tmp_path / "b.txt").write_text("needle", encoding="utf-8")
    for files in (LocalFilesystem(tmp_path), worker_files):
        async with mount_plugin(
            FileTools(), services=(CustomWorkspace(filesystem=files),)
        ) as tools:
            result = await tools.grep("needle", pattern="*")
        assert result.matches == ("b.txt:1: needle",)
        assert result.scanned_files == 1
        assert result.notes == ()


@pytest.mark.parametrize("limit", [None, 1000, 257])
async def test_text_reads_fail_explicitly_when_byte_budget_is_too_small(
    tmp_path, worker_files, limit
):
    (tmp_path / "large.txt").write_text("x" * 2000, encoding="utf-8")
    with pytest.raises(ValueError, match="max_transfer_bytes"):
        await worker_files.read(Path("large.txt"), limit=limit)
    assert await worker_files.read(Path("large.txt"), offset=256, limit=256) == "x" * 256
    assert not worker_files.transport.closed


async def test_read_file_never_returns_silently_shortened_content(tmp_path, worker_files):
    (tmp_path / "large.txt").write_text("x" * 2000, encoding="utf-8")
    async with mount_plugin(
        FileTools(), services=(CustomWorkspace(filesystem=worker_files),)
    ) as tools:
        with pytest.raises(ValueError, match="max_transfer_bytes"):
            await tools.read_file("large.txt", limit=1000)
        page = await tools.read_file("large.txt", limit=255)
    assert page.startswith("x" * 255)
    assert "offset=255, limit=255" in page


async def test_text_ranges_count_characters_and_transfer_budget_counts_bytes(
    tmp_path, worker_files
):
    (tmp_path / "unicode.txt").write_text("ä" + "😀" * 65, encoding="utf-8")
    assert await worker_files.read(Path("unicode.txt"), offset=1, limit=64) == "😀" * 64
    with pytest.raises(ValueError, match="max_transfer_bytes"):
        await worker_files.read(Path("unicode.txt"), offset=1, limit=65)
    (tmp_path / "short.txt").write_text("x" * 256, encoding="utf-8")
    assert await worker_files.read(Path("short.txt"), limit=1000) == "x" * 256
    assert await worker_files.read(Path("short.txt"), offset=256, limit=1000) == ""
    assert await worker_files.read("unicode.txt", limit=0) == ""


async def test_backend_grep_searches_beyond_transfer_limit_without_transferring_previews(
    tmp_path, worker_files
):
    (tmp_path / "text.txt").write_text("x" * 2000 + "\nneedle", encoding="utf-8")
    result = await worker_files.grep("needle", pattern="*")
    assert result.matches == ("text.txt:2: needle",)
    assert result.scanned_files == 1
    assert result.notes == ()
    assert len(worker_files.transport.calls) == 1
    with pytest.raises(ValueError, match="max_transfer_bytes"):
        await search_files(worker_files, "needle", pattern="*")


async def test_backend_grep_never_silently_drops_oversized_results(tmp_path, worker_files):
    (tmp_path / "text.txt").write_text("needle" * 100, encoding="utf-8")
    with pytest.raises(ValueError, match="Search response exceeds max_transfer_bytes"):
        await worker_files.grep("needle", pattern="*")
    assert not worker_files.transport.closed


@pytest.mark.parametrize("case", ["match_limit", "preview", "long_line", "directories"])
async def test_local_and_remote_search_limits_have_same_results(tmp_path, worker_files, case):
    limit = 100
    if case == "match_limit":
        (tmp_path / "text.txt").write_text("needle\n" * 3, encoding="utf-8")
        limit = 1
    elif case == "preview":
        (tmp_path / "text.txt").write_text("needle\n" + "x" * 200_000, encoding="utf-8")
    elif case == "long_line":
        (tmp_path / "text.txt").write_text("needle" + "ä" * 1500, encoding="utf-8")
    else:
        (tmp_path / "a.dir").mkdir()
        (tmp_path / "b.txt").write_text("needle", encoding="utf-8")
    worker_files.config = worker_files.config.model_copy(
        update={"limits": SandboxLimits(max_transfer_bytes=4096)}
    )
    expected = await LocalFilesystem(tmp_path).grep("needle", pattern="*", limit=limit)
    assert await worker_files.grep("needle", pattern="*", limit=limit) == expected
    assert len(worker_files.transport.calls) == 1


async def test_docker_grep_for_1000_files_uses_one_exec_and_caches_worker_source(
    tmp_path, monkeypatch, worker_files
):
    from harnessed.backends.docker import backend as docker

    for number in range(1000):
        (tmp_path / f"{number:04}.txt").write_text("no matches", encoding="utf-8")
    operations = []
    scripts = []
    original_source = docker.worker_source

    def build_script():
        source = original_source()
        scripts.append(source)
        return source

    async def run(argv, *, input=b"", **kwargs):
        if "info" in argv:
            info = {
                "OSType": "linux",
                "MemoryLimit": True,
                "SwapLimit": True,
                "PidsLimit": True,
                "CpuCfsQuota": True,
            }
            return ProcessOutput(0, json.dumps(info).encode(), b"")
        if "image" in argv:
            return ProcessOutput(0, b"null", b"")
        if "exec" in argv:
            operations.append(json.loads(input)["operation"])
            return ProcessOutput(0, worker.response(input.decode()).encode(), b"")
        return ProcessOutput(0, b"", b"")

    monkeypatch.setattr(docker, "worker_source", build_script)
    monkeypatch.setattr(docker, "run_process", run)
    async with aclosing(docker.DockerRuntime(image="test")) as backend:
        await backend.start(worker_files.config)
        assert operations == ["stat"]
        async with mount_plugin(
            FileTools(), services=(CustomWorkspace(filesystem=backend.filesystem),)
        ) as tools:
            result = await tools.grep("needle", pattern="*")
        assert result.matches == () and result.scanned_files == 1000
        assert result.notes == ()
        assert operations == ["stat", "grep"]
        (tmp_path / "1000.txt").write_text("no matches", encoding="utf-8")
        bounded = await backend.filesystem.grep("needle", pattern="*")
        local = await LocalFilesystem(tmp_path).grep("needle", pattern="*")
        assert bounded == local and bounded.scanned_files == 1000
        assert bounded.notes == ("Path limit reached; narrow the glob pattern to search further.",)
        assert operations == ["stat", "grep", "grep"]
        assert len(scripts) == 1


class CommandTransport:
    def __init__(self, outcome):
        self.outcome = outcome
        self.closed = False
        self.deadlines = []

    async def exchange(self, request, *, timeout_seconds, max_output_bytes):
        self.deadlines.append((request.timeout_seconds, timeout_seconds))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        result = {"returncode": 0, "stdout": "done", "stderr": "", "timed_out": self.outcome}
        reply = {"value": result, "error": None, "error_type": None}
        return ProcessOutput(0, json.dumps(reply).encode(), b"")

    async def aclose(self):
        self.closed = True


async def test_a_command_stopped_at_its_deadline_leaves_the_sandbox_open(tmp_path):
    transport = CommandTransport(outcome=True)
    client = WorkerClient(transport, SandboxConfig(workspace=Workspace.mount(tmp_path)))
    with pytest.raises(SandboxTimeout, match="deadline of 3 seconds and was stopped"):
        await client.run(["slow"], cwd=Path(), timeout_seconds=3)
    assert not transport.closed
    ((command_seconds, transport_seconds),) = transport.deadlines
    assert command_seconds == 3
    assert transport_seconds > command_seconds, "The worker needs time to report its deadline"

    transport.outcome = False
    result = await client.run(["fast"])
    assert transport.deadlines[-1][0] == 30
    assert result.stdout == "done"


@pytest.mark.parametrize(
    ("failure", "closed"),
    [(TimeoutError("no reply"), True), (QueueTimeout("busy"), False)],
    ids=["lost_worker", "never_sent"],
)
async def test_only_an_unanswered_request_closes_the_sandbox(tmp_path, failure, closed):
    transport = CommandTransport(outcome=failure)
    client = WorkerClient(transport, SandboxConfig(workspace=Workspace.mount(tmp_path)))
    with pytest.raises(TimeoutError):
        await client.run(["command"], cwd=Path(), timeout_seconds=3)
    assert transport.closed is closed


@pytest.fixture
def run_until_deadline(tmp_path, monkeypatch):
    monkeypatch.setattr(worker_runtime, "PurePosixPath", lambda *_parts: tmp_path)

    def run():
        script = "sleep 30 & echo started; wait"
        request = Request(Operation.RUN, argv=("sh", "-c", script), timeout_seconds=0.5)
        return json.loads(worker.response(encode(request).decode()))

    return run


@pytest.mark.skipif(os.name == "nt", reason="The worker stops POSIX process groups")
def test_worker_stops_a_command_with_its_children_at_the_deadline(run_until_deadline):
    reply = run_until_deadline()
    assert reply["error"] is None
    assert reply["value"]["timed_out"] is True
    assert reply["value"]["stdout"] == "started\n"


@pytest.mark.skipif(os.name == "nt", reason="The worker stops POSIX process groups")
@pytest.mark.parametrize(
    ("platform", "error_type"), [("darwin", None), ("linux", "PermissionError")]
)
def test_worker_ignores_a_denied_kill_of_exited_processes_only_on_macos(
    run_until_deadline, monkeypatch, platform, error_type
):
    kill_group = os.killpg
    killed = []

    def deny_after_the_first_kill(group, signal_number):
        if killed:
            raise PermissionError("Operation not permitted")
        killed.append(group)
        kill_group(group, signal_number)

    monkeypatch.setattr(worker_runtime.os, "killpg", deny_after_the_first_kill)
    monkeypatch.setattr(worker_runtime, "sys", SimpleNamespace(platform=platform, argv=["-c"]))
    reply = run_until_deadline()
    assert killed, "The deadline must stop the command"
    assert reply["error_type"] == error_type


@asynccontextmanager
async def echoing_worker(*, reply_seconds: float) -> AsyncIterator[WorkerProcess]:
    async with aclosing(WorkerProcess()) as channel:
        await channel.start(
            [
                sys.executable,
                "-u",
                "-c",
                "import sys, time\n"
                "print('{\"ready\":true}', flush=True)\n"
                "for line in sys.stdin:\n"
                f"    time.sleep({reply_seconds})\n"
                "    print(line.strip(), flush=True)\n",
            ],
            timeout_seconds=5,
            maximum=1024,
        )
        yield channel


async def test_worker_request_timeout_includes_waiting_for_serialized_channel():
    async with echoing_worker(reply_seconds=30) as channel:
        running = asyncio.create_task(
            channel.request(Request(Operation.EXISTS), timeout_seconds=60, maximum=1024)
        )
        await asyncio.sleep(0)
        request = Request(Operation.EXISTS, timeout_seconds=_REQUEST_TIMEOUT_SECONDS)
        async with asyncio.timeout(_WATCHDOG_SECONDS) as watchdog:
            with pytest.raises(QueueTimeout, match="nothing ran"):
                await channel.request(request, timeout_seconds=60, maximum=1024)
        assert not watchdog.expired(), "Queued request outlived its timeout"
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)


async def test_worker_io_uses_time_remaining_after_queue_wait():
    async with echoing_worker(reply_seconds=0.35) as channel:

        def send(path: str, *, timeout_seconds: float, transport_seconds: float):
            request = Request(Operation.EXISTS, path=path, timeout_seconds=timeout_seconds)
            return channel.request(request, timeout_seconds=transport_seconds, maximum=1024)

        first = asyncio.create_task(send("first", timeout_seconds=3, transport_seconds=3))
        await asyncio.sleep(0)
        queued = json.loads((await send("queued", timeout_seconds=3, transport_seconds=5)).stdout)
        assert json.loads((await asyncio.wait_for(first, timeout=5)).stdout)["path"] == "first"
        assert queued["timeout_seconds"] < 2.9, "The queue wait must count against the deadline"

        blocking = asyncio.create_task(send("blocking", timeout_seconds=3, transport_seconds=3))
        await asyncio.sleep(0)
        with pytest.raises(TimeoutError):
            await send("late", timeout_seconds=0.5, transport_seconds=0.5)
        await asyncio.wait_for(blocking, timeout=5)


async def test_worker_command_timeout_keeps_both_output_streams(worker_files, monkeypatch):
    def timeout(payload):
        assert 0 < json.loads(payload)["timeout_seconds"] <= 1
        value = {"returncode": -9, "stdout": "partial", "stderr": "warning", "timed_out": True}
        return json.dumps({"value": value, "error": None, "error_type": None})

    monkeypatch.setattr(worker, "response", timeout)
    with pytest.raises(SandboxTimeout) as raised:
        await worker_files.run(["example"], cwd=Path(), timeout_seconds=1)
    assert raised.value.stdout == "partial"
    assert raised.value.stderr == "warning"
