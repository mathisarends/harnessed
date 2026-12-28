import asyncio
import contextlib
import json
import os
from collections.abc import Awaitable
from dataclasses import asdict, dataclass, replace

from harnessed.errors import SandboxError, SandboxTimeout
from harnessed.integrations.sandbox.errors import SandboxBusyError

from .worker import Request

_DISCONNECT_SECONDS = 5.0

_MIN_DEADLINE_SECONDS = 0.001


@dataclass(frozen=True, slots=True)
class ProcessOutput:
    returncode: int
    stdout: bytes
    stderr: bytes


class QueueTimeout(SandboxTimeout):
    pass


def encode(request: Request) -> bytes:
    return json.dumps(asdict(request), ensure_ascii=True).encode("utf-8")


async def run_process(
    argv: list[str],
    *,
    timeout_seconds: float,
    input: bytes = b"",
    max_output_bytes: int = 1_048_576,
) -> ProcessOutput:
    spawning = asyncio.create_task(
        asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
    )
    process: asyncio.subprocess.Process | None = None
    readers: list[asyncio.Task[bytes]] = []

    async def capture(stream: asyncio.StreamReader) -> bytes:
        data = bytearray()
        while chunk := await stream.read(65_536):
            if len(data) + len(chunk) > max_output_bytes:
                raise SandboxError("Sandbox transport output exceeded its capture limit")
            data.extend(chunk)
        return bytes(data)

    async def send() -> None:
        assert process is not None and process.stdin is not None
        try:
            process.stdin.write(input)
            await process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            process.stdin.close()
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                await process.stdin.wait_closed()

    sending: asyncio.Task[None] | None = None
    try:
        async with asyncio.timeout(timeout_seconds):
            process = await asyncio.shield(spawning)
            assert process.stdout is not None and process.stderr is not None
            readers = [
                asyncio.create_task(capture(process.stdout)),
                asyncio.create_task(capture(process.stderr)),
            ]
            sending = asyncio.create_task(send())
            await asyncio.gather(*readers, sending)
            stdout, stderr = (task.result() for task in readers)
            returncode = await process.wait()
            return ProcessOutput(returncode, stdout, stderr)
    except FileNotFoundError as error:
        raise SandboxError(f"Required sandbox executable is unavailable: {argv[0]}") from error
    finally:

        async def cleanup() -> None:
            nonlocal process
            if process is None:
                try:
                    process = await spawning
                except OSError:
                    return
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
            for task in [*readers, *([sending] if sending is not None else [])]:
                task.cancel()
            await asyncio.gather(*readers, *([sending] if sending else []), return_exceptions=True)
            await process.wait()

        await finish(cleanup())


async def finish[T](work: Awaitable[T]) -> T:
    task = asyncio.ensure_future(work)
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            continue
    return task.result()


class WorkerProcess:
    def __init__(self) -> None:
        self.process: asyncio.subprocess.Process | None = None
        self.stderr = bytearray()
        self._drain: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()

    async def start(self, argv: list[str], *, timeout_seconds: float, maximum: int) -> None:
        spawning = asyncio.create_task(
            asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=maximum,
                creationflags=0x08000000 if os.name == "nt" else 0,
            )
        )
        try:
            self.process = await asyncio.shield(spawning)
        except BaseException:
            with contextlib.suppress(OSError):
                self.process = await finish(spawning)
            raise

        self._drain = asyncio.create_task(self._drain_stderr())
        async with asyncio.timeout(timeout_seconds):
            assert self.process.stdout is not None
            ready = await self.process.stdout.readline()
        if ready.strip() == b'{"busy":true}':
            raise SandboxBusyError("Sandbox already has an active connection")
        if ready.strip() != b'{"ready":true}':
            raise SandboxError("Sandbox worker did not become ready: " + self._diagnostics())

    async def request(
        self, request: Request, *, timeout_seconds: float, maximum: int
    ) -> ProcessOutput:
        clock = asyncio.get_running_loop()
        queued_at = clock.time()
        try:
            async with asyncio.timeout(request.timeout_seconds):
                await self._lock.acquire()
        except TimeoutError as error:
            raise QueueTimeout("The sandbox was busy until the deadline; nothing ran") from error
        try:
            waited_seconds = clock.time() - queued_at
            remaining_seconds = max(request.timeout_seconds - waited_seconds, _MIN_DEADLINE_SECONDS)
            payload = encode(replace(request, timeout_seconds=remaining_seconds))
            async with asyncio.timeout(timeout_seconds - waited_seconds):
                return await self._exchange(payload, maximum)
        finally:
            self._lock.release()

    async def disconnect(self) -> None:
        process = self.process
        try:
            if process is not None and process.stdin is not None and process.returncode is None:
                process.stdin.close()
                async with asyncio.timeout(_DISCONNECT_SECONDS):
                    await process.wait()
        finally:
            await self.aclose()

    async def aclose(self) -> None:
        process = self.process
        if process is None:
            return
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
        await process.wait()
        if self._drain is not None:
            self._drain.cancel()
            await asyncio.gather(self._drain, return_exceptions=True)

    async def _drain_stderr(self) -> None:
        assert self.process is not None and self.process.stderr is not None
        while chunk := await self.process.stderr.read(65_536):
            self.stderr.extend(chunk[: max(0, 8192 - len(self.stderr))])

    async def _exchange(self, payload: bytes, maximum: int) -> ProcessOutput:
        process = self.process
        if process is None or process.returncode is not None:
            raise SandboxError("Sandbox worker is closed: " + self._diagnostics())
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(payload + b"\n")
        await process.stdin.drain()
        try:
            reply = await process.stdout.readline()
        except ValueError as error:
            raise SandboxError("Sandbox response exceeds its transport limit") from error
        if not reply or len(reply) > maximum:
            raise SandboxError("Sandbox worker returned an empty or oversized response")
        return ProcessOutput(0, reply, b"")

    def _diagnostics(self) -> str:
        return self.stderr.decode("utf-8", errors="replace")
