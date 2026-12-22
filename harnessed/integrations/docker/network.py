import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Protocol

from harnessed.errors import NetworkUnavailable
from harnessed.integrations.sandbox import NetworkAccess, SandboxConfig, SandboxError
from harnessed.integrations.sandbox.client import WorkerClient, WorkerTransport
from harnessed.integrations.sandbox.process import QueueTimeout, finish
from harnessed.integrations.sandbox.types import ProcessOutput
from harnessed.integrations.sandbox.worker import Request
from harnessed.shell import ProcResult

_OFFLINE = "none"
_ONLINE = "bridge"
_OWN_PROCESSES = 2
_MIN_DEADLINE_SECONDS = 0.001


class RequestGate:
    def __init__(self) -> None:
        self._active = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._open = asyncio.Event()
        self._open.set()

    @asynccontextmanager
    async def shared(self, request: Request) -> AsyncGenerator[Request]:
        started_at = asyncio.get_running_loop().time()
        async with _turn(request):
            await self._wait_until_open()
        self._active += 1
        self._idle.clear()
        try:
            yield _shortened(request, started_at)
        finally:
            self._active -= 1
            if not self._active:
                self._idle.set()

    @asynccontextmanager
    async def exclusive(self, request: Request) -> AsyncGenerator[Request]:
        started_at = asyncio.get_running_loop().time()
        async with _turn(request):
            await self._wait_until_open()
        self._open.clear()
        try:
            async with _turn(_shortened(request, started_at)):
                await self._idle.wait()
            yield _shortened(request, started_at)
        finally:
            self._open.set()

    async def _wait_until_open(self) -> None:
        while not self._open.is_set():
            await self._open.wait()


class Container(WorkerTransport, Protocol):
    name: str

    @property
    def closed(self) -> bool:
        """Whether the container was already removed or is being removed."""
        ...

    async def command(self, argv: list[str], *, timeout_seconds: float = 30.0) -> ProcessOutput:
        """Run one Docker CLI command on the host."""
        ...

    async def execute(
        self, request: Request, *, timeout_seconds: float, max_output_bytes: int
    ) -> ProcessOutput:
        """Run one worker exchange without waiting for the gate."""
        ...


class NetworkTransport:
    def __init__(self, container: Container, gate: RequestGate) -> None:
        self._container = container
        self._gate = gate

    async def aclose(self) -> None:
        await self._container.aclose()

    async def exchange(
        self, request: Request, *, timeout_seconds: float, max_output_bytes: int
    ) -> ProcessOutput:
        async with self._gate.exclusive(request) as turn:
            await self._require_idle_container()
            try:
                await self._connect()
                return await self._container.execute(
                    turn, timeout_seconds=timeout_seconds, max_output_bytes=max_output_bytes
                )
            finally:
                await finish(self._disconnect())

    async def _require_idle_container(self) -> None:
        output = await self._container.command(
            ["top", self._container.name, "-eo", "pid,stat,comm"]
        )
        if output.returncode:
            raise NetworkUnavailable("Docker could not list the processes of the sandbox")
        rows = [
            line.split(maxsplit=2)
            for line in output.stdout.decode("utf-8", errors="replace").splitlines()[1:]
        ]
        running = [row[-1] for row in rows if len(row) == 3 and not row[1].startswith("Z")]
        if len(running) > _OWN_PROCESSES:
            names = ", ".join(running[_OWN_PROCESSES:])
            raise NetworkUnavailable(
                f"Earlier commands left processes running that would get network access too: "
                f"{names}. Stop them first; nothing ran"
            )

    async def _connect(self) -> None:
        name = self._container.name
        for argv in (["disconnect", _OFFLINE, name], ["connect", _ONLINE, name]):
            output = await self._container.command(["network", *argv])
            if output.returncode:
                detail = output.stderr.decode("utf-8", errors="replace")[:2000]
                raise NetworkUnavailable(f"Docker could not connect the sandbox: {detail}")

    async def _disconnect(self) -> None:
        if self._container.closed:
            return
        try:
            offline = await self._go_offline()
        except (OSError, SandboxError, ValueError):
            offline = False
        if not offline:
            await self._container.aclose()
            raise SandboxError("Docker could not disconnect the sandbox, so it was closed")

    async def _go_offline(self) -> bool:
        name = self._container.name
        await self._container.command(["network", "disconnect", "--force", _ONLINE, name])
        await self._container.command(["network", "connect", _OFFLINE, name])
        output = await self._container.command(
            ["inspect", "--format", "{{json .NetworkSettings.Networks}}", name]
        )
        return output.returncode == 0 and set(json.loads(output.stdout)) == {_OFFLINE}


class DockerClient(WorkerClient):
    def __init__(self, transport: Container, config: SandboxConfig, *, gate: RequestGate) -> None:
        super().__init__(transport, config)
        self._connected = (
            self
            if config.network is NetworkAccess.ENABLED
            else WorkerClient(NetworkTransport(transport, gate), config)
        )

    async def run_with_network(
        self, argv: list[str], *, cwd: Path, timeout_seconds: float
    ) -> ProcResult:
        return await self._connected.run(argv, cwd=cwd, timeout_seconds=timeout_seconds)


@asynccontextmanager
async def _turn(request: Request) -> AsyncGenerator[None]:
    try:
        async with asyncio.timeout(request.timeout_seconds):
            yield
    except TimeoutError as error:
        raise QueueTimeout("The sandbox was busy until the deadline; nothing ran") from error


def _shortened(request: Request, started_at: float) -> Request:
    waited_seconds = asyncio.get_running_loop().time() - started_at
    remaining_seconds = max(request.timeout_seconds - waited_seconds, _MIN_DEADLINE_SECONDS)
    return replace(request, timeout_seconds=remaining_seconds)
