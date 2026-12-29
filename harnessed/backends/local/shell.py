from __future__ import annotations

import asyncio
import contextlib
import os
import signal
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Annotated, NamedTuple, override

from pydantic import Field

from harnessed.backends.shell import (
    EnvironmentVariables,
    ProcessResult,
    ProcessSnapshot,
    ProcessState,
    RunningProcess,
)
from harnessed.errors import CommandTimeout, ConfigError, LifecycleError
from harnessed.models import ShellExecution
from harnessed.plugin import PluginConfig

if os.name == "nt":
    from .windows import WindowsJob


class _Options(PluginConfig):
    max_timeout_seconds: Annotated[float, Field(gt=0, le=600)] = 600.0
    max_output_bytes: Annotated[int, Field(ge=256)] = 1_048_576
    env: EnvironmentVariables | None = None


class _Command(PluginConfig):
    argv: Annotated[tuple[str, ...], Field(min_length=1, strict=False)]
    timeout_seconds: Annotated[float, Field(gt=0, le=600)]


class LocalShell:
    def __init__(
        self,
        *,
        root: str | Path = ".",
        max_timeout_seconds: float = 600.0,
        max_output_bytes: int = 1_048_576,
        env: Mapping[str, str] | None = None,
    ) -> None:
        path = Path(root)
        self.root = path.absolute()
        self.options = _Options(
            max_timeout_seconds=max_timeout_seconds,
            max_output_bytes=max_output_bytes,
            env=dict(env) if env is not None else None,
        )

    def shell_execution(self, cwd: Path) -> ShellExecution:
        return ShellExecution(
            environment="local", working_directory=str((self.root / cwd).resolve())
        )

    async def run(
        self, argv: list[str], *, cwd: Path = Path(), timeout_seconds: float = 30.0
    ) -> ProcessResult:
        process = await self._start(
            argv, cwd=cwd, timeout_seconds=timeout_seconds, interactive=False
        )
        try:
            result = await process.wait()
        except asyncio.CancelledError:
            await process.terminate()
            raise
        if result.state is ProcessState.TIMED_OUT:
            raise CommandTimeout(
                "Command exceeded its deadline", stdout=result.stdout, stderr=result.stderr
            ) from process.failure
        if process.failure is not None:
            raise process.failure
        assert result.returncode is not None
        return ProcessResult(result.returncode, result.stdout, result.stderr)

    async def start(self, argv: list[str], *, cwd: Path, timeout_seconds: float) -> RunningProcess:
        return await self._start(argv, cwd=cwd, timeout_seconds=timeout_seconds, interactive=True)

    async def _start(
        self, argv: list[str], *, cwd: Path, timeout_seconds: float, interactive: bool
    ) -> _LocalProcess:
        command = _Command(argv=argv, timeout_seconds=timeout_seconds)
        if command.timeout_seconds > self.options.max_timeout_seconds:
            raise ConfigError(
                f"timeout must not exceed {self.options.max_timeout_seconds:g} seconds"
            )
        process = _LocalProcess(
            command,
            self.root / cwd,
            execute=self._execute,
            max_output_bytes=self.options.max_output_bytes,
            interactive=interactive,
        )
        try:
            await process.started.wait()
        except asyncio.CancelledError:
            await process.terminate()
            raise
        return process

    async def _execute(self, owned: _LocalProcess) -> ProcessResult:
        command = owned.command
        job = WindowsJob() if os.name == "nt" else None
        process: asyncio.SubprocessTransport | None = None
        terminated = False
        protocol = owned.protocol

        def terminate() -> None:
            nonlocal terminated
            if terminated:
                return
            terminated = True
            if job is not None:
                job.close()
            elif process is not None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.get_pid(), signal.SIGKILL)
            if process is not None and process.get_returncode() is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()

        spawning = asyncio.create_task(
            asyncio.get_running_loop().subprocess_exec(
                lambda: protocol,
                *command.argv,
                cwd=owned.cwd,
                env=self.options.env,
                stdin=asyncio.subprocess.PIPE if owned.interactive else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                creationflags=(0x00000004 | 0x00000200) if job else 0,
                start_new_session=os.name != "nt",
            )
        )
        try:
            async with asyncio.timeout(command.timeout_seconds):
                process, _ = await asyncio.shield(spawning)
                if job is not None:
                    job.attach_and_resume(process.get_pid())
                owned.transport = process
                owned.launched.set()
                await protocol.exited.wait()
                terminate()
                await protocol.closed.wait()
            returncode = process.get_returncode()
            assert returncode is not None
            return ProcessResult(returncode, protocol.stdout.text(), protocol.stderr.text())
        finally:

            async def cleanup() -> None:
                nonlocal process
                try:
                    if process is None:
                        process, _ = await spawning
                finally:
                    terminate()
                if process is not None:
                    await protocol.closed.wait()
                    process.close()

            cleanup_task = asyncio.create_task(cleanup())
            while not cleanup_task.done():
                try:
                    await asyncio.shield(cleanup_task)
                except asyncio.CancelledError:
                    continue
            cleanup_task.result()


class _Output(NamedTuple):
    stdout: str
    stderr: str


class _LocalProcess:
    def __init__(
        self,
        command: _Command,
        cwd: Path,
        *,
        execute: Callable[[_LocalProcess], Awaitable[ProcessResult]],
        max_output_bytes: int,
        interactive: bool,
    ) -> None:
        self.command = command
        self.cwd = cwd
        self.interactive = interactive
        self.protocol = _ProcessProtocol(max_output_bytes, tail=interactive)
        self.transport: asyncio.SubprocessTransport | None = None
        self.failure: Exception | None = None
        self.state = ProcessState.RUNNING
        self.returncode: int | None = None
        self.started = asyncio.Event()
        self.launched = asyncio.Event()
        self._writes = asyncio.Lock()
        self._task = asyncio.create_task(self._run(execute), name="harnessed:shell-process")

    async def wait(self) -> ProcessSnapshot:
        await asyncio.shield(self._task)
        return self.snapshot()

    async def terminate(self) -> ProcessSnapshot:
        if not self._task.done() and not self._task.cancelling():
            self._task.cancel()
        while not self._task.done():
            try:
                await asyncio.shield(self._task)
            except asyncio.CancelledError:
                continue
        if self._task.cancelled():
            self.state = ProcessState.CANCELLED
            self.launched.set()
        else:
            self._task.result()
        return self.snapshot()

    def snapshot(self) -> ProcessSnapshot:
        output = self.protocol.output()
        failure = (
            f"{type(self.failure).__name__}: {self.failure}" if self.failure is not None else None
        )
        return ProcessSnapshot(self.state, self.returncode, output.stdout, output.stderr, failure)

    async def write(self, text: str, *, eof: bool = False) -> None:
        async with self._writes:
            await self.launched.wait()
            if self.transport is None or self.state != ProcessState.RUNNING:
                raise LifecycleError("Command is no longer running")
            pipe = self.transport.get_pipe_transport(0)
            if not isinstance(pipe, asyncio.WriteTransport) or pipe.is_closing():
                raise LifecycleError("Command stdin is closed")
            pipe.write(text.encode("utf-8"))
            if eof:
                pipe.write_eof()
            await self.protocol.drained()

    async def _run(self, execute: Callable[[_LocalProcess], Awaitable[ProcessResult]]) -> None:
        self.started.set()
        state = ProcessState.EXITED
        try:
            result = await execute(self)
            self.returncode = result.returncode
        except asyncio.CancelledError:
            state = ProcessState.CANCELLED
        except TimeoutError as error:
            self.failure = error
            state = ProcessState.TIMED_OUT
        except Exception as error:  # noqa: BLE001 -- Any backend failure becomes a terminal process state.
            self.failure = error
            state = ProcessState.FAILED
        finally:
            self.state = state
            self.launched.set()


class _ProcessProtocol(asyncio.SubprocessProtocol):
    def __init__(self, max_output_bytes: int, *, tail: bool = False) -> None:
        self.stdout = _Capture(max_output_bytes // 2, "stdout", tail=tail)
        self.stderr = _Capture(max_output_bytes // 2, "stderr", tail=tail)
        self.exited = asyncio.Event()
        self.closed = asyncio.Event()
        self.writable = asyncio.Event()
        self.writable.set()

    def output(self) -> _Output:
        return _Output(self.stdout.text(), self.stderr.text())

    async def drained(self) -> None:
        await self.writable.wait()

    def pipe_data_received(self, fd: int, data: bytes) -> None:
        (self.stdout if fd == 1 else self.stderr).feed(data)

    def process_exited(self) -> None:
        self.exited.set()

    def pause_writing(self) -> None:
        self.writable.clear()

    def resume_writing(self) -> None:
        self.writable.set()

    @override
    def connection_lost(self, exc: Exception | None) -> None:
        self.writable.set()
        self.closed.set()


class _Capture:
    def __init__(self, limit: int, name: str, *, tail: bool = False) -> None:
        self.limit = limit
        self.name = name
        self._tail = tail
        self.data = bytearray()
        self._total = 0

    def feed(self, chunk: bytes) -> None:
        self._total += len(chunk)
        if self._tail:
            self.data.extend(chunk[-self.limit :])
            del self.data[: max(0, len(self.data) - self.limit)]
        else:
            self.data.extend(chunk[: max(0, self.limit - len(self.data))])

    def text(self) -> str:
        content = self.data.decode(errors="replace")
        if self._total > len(self.data):
            position = "latest " if self._tail else ""
            kept = len(self.data)
            content += (
                f"\n[{self.name} truncated: kept {position}{kept} of {self._total} bytes. "
                "Filter output or use a smaller range.]"
            )
        return content
