import json
import os
import select
import selectors
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import asdict
from pathlib import Path, PurePosixPath

from . import archive, filesystem
from .models import PROTOCOL_VERSION, CommandResult, Operation, Request, RequestDocument

try:
    import ctypes
    import fcntl
except ImportError:
    ctypes = None
    fcntl = None


_PR_SET_CHILD_SUBREAPER = 36


def command(request: Request) -> CommandResult:
    if sys.platform == "win32":
        raise RuntimeError("The sandbox worker must execute inside a POSIX sandbox")
    if not request.argv or request.timeout_seconds <= 0 or request.max_output_bytes < 256:
        raise ValueError("Invalid command arguments or limits")
    components = filesystem.parts(request.path)
    process = subprocess.Popen(
        request.argv,
        cwd=PurePosixPath("/workspace", *components),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    assert process.stdout is not None and process.stderr is not None
    captures = {"stdout": bytearray(), "stderr": bytearray()}
    totals = {"stdout": 0, "stderr": 0}
    budget = request.max_output_bytes // 2
    deadline = time.monotonic() + request.timeout_seconds
    timed_out = False

    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ, "stdout")
            selector.register(process.stderr, selectors.EVENT_READ, "stderr")
            while selector.get_map() or process.poll() is None:
                if time.monotonic() >= deadline or _disconnected():
                    timed_out = True
                    _kill_group(process.pid)
                    break
                if process.poll() is not None:
                    _kill_group(process.pid)
                for key, _ in selector.select(timeout=0.05):
                    chunk = os.read(key.fd, 65_536)
                    if not chunk:
                        selector.unregister(key.fd)
                        continue
                    name = key.data
                    totals[name] += len(chunk)
                    captures[name].extend(chunk[: max(0, budget - len(captures[name]))])
        try:
            process.wait(timeout=max(0.01, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            timed_out = True
    finally:
        _kill_group(process.pid)
        process.wait()
        process.stdout.close()
        process.stderr.close()
        if "--exclusive" in sys.argv:
            _reap_descendants()

    def text(name: str) -> str:
        data = captures[name]
        value = data.decode("utf-8", errors="replace")
        if totals[name] > len(data):
            value += f"\n[{name} truncated: kept {len(data)} of {totals[name]} bytes.]"
        return value

    return CommandResult(process.returncode, text("stdout"), text("stderr"), timed_out)


def main() -> None:
    if sys.version_info < (3, 12):  # noqa: UP036 -- Executed in application-supplied images.
        raise RuntimeError("Sandbox helpers require Python 3.12+")
    if "--exclusive" in sys.argv:
        _serve_exclusive()
    elif "--serve" in sys.argv:
        print('{"ready":true}', flush=True)
        for line in sys.stdin:
            print(response(line), flush=True)
    else:
        print(response(sys.stdin.read()), flush=True)


def response(payload: str) -> str:
    try:
        data: RequestDocument = json.loads(payload)
        if data.get("version", PROTOCOL_VERSION) != PROTOCOL_VERSION:
            raise ValueError("Unsupported sandbox protocol version")
        data["operation"] = Operation(data["operation"])
        request = Request(**data)
        value = _dispatch(request)
        response = {"value": value, "error": None, "error_type": None}
    except (OSError, ValueError, UnicodeError) as error:
        response = {"value": None, "error": str(error), "error_type": type(error).__name__}
    return json.dumps(response, ensure_ascii=True, default=asdict)


def _serve_exclusive() -> None:
    if sys.platform != "linux" or fcntl is None or ctypes is None:
        raise RuntimeError("Docker requires a Linux worker")
    fd = os.open("/tmp", os.O_DIRECTORY | os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('{"busy":true}', flush=True)
            return
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(_PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "Cannot supervise sandbox descendants")
        _children().read_text()
        print('{"ready":true}', flush=True)
        for line in sys.stdin:
            print(response(line), flush=True)
    finally:
        os.close(fd)


def _reap_descendants() -> None:
    if sys.platform != "linux":
        return
    while children := _children().read_text().split():
        for child in children:
            pid = int(child)
            with suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)


def _children() -> Path:
    return Path(f"/proc/self/task/{os.getpid()}/children")


def _disconnected() -> bool:
    if sys.platform != "linux" or "--exclusive" not in sys.argv:
        return False
    poller = select.poll()
    poller.register(sys.stdin, select.POLLHUP | select.POLLERR)
    return bool(poller.poll(0))


def _kill_group(group: int) -> None:
    assert sys.platform != "win32"
    already_exited: tuple[type[OSError], ...] = (ProcessLookupError,)
    if sys.platform == "darwin":
        unreaped_group_error = PermissionError
        already_exited = (ProcessLookupError, unreaped_group_error)
    with suppress(*already_exited):
        os.killpg(group, signal.SIGKILL)


def _dispatch(request: Request) -> object:
    if sys.platform == "win32":
        raise RuntimeError("The sandbox worker must execute inside a POSIX sandbox")
    handler = _HANDLERS.get(request.operation)
    if handler is None:
        raise ValueError("Unknown sandbox operation")
    return handler(request)


def _write(request: Request) -> None:
    filesystem.write(request.path, request.text, request.max_transfer_bytes)


def _stat(request: Request) -> filesystem.EntryMetadata:
    return filesystem.metadata(request.path)


_HANDLERS: dict[Operation, Callable[[Request], object]] = {
    Operation.RUN: command,
    Operation.READ: filesystem.read,
    Operation.WRITE: _write,
    Operation.REPLACE: filesystem.replace,
    Operation.DELETE: filesystem.delete,
    Operation.EXISTS: filesystem.exists,
    Operation.STAT: _stat,
    Operation.LIST: filesystem.list_entries,
    Operation.GLOB: filesystem.glob,
    Operation.GREP: filesystem.grep,
    Operation.READ_BYTES: filesystem.read_bytes,
    Operation.IMPORT: archive.import_archive,
    Operation.SNAPSHOT: archive.snapshot,
}
