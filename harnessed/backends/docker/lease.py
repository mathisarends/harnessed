from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from harnessed.errors import SandboxError
from harnessed.kernel import PluginScope, run_sync
from harnessed.sandbox import SandboxBusyError, SandboxConfig
from harnessed.sandbox.bundle import worker_source
from harnessed.sandbox.client import WorkerClient
from harnessed.sandbox.process import ProcessOutput, WorkerProcess, finish
from harnessed.sandbox.worker import Request

from .network import RequestGate


class DockerLease:
    def __init__(self, config: SandboxConfig) -> None:
        self.config = config
        self._channel = WorkerProcess()
        self._mounted: DockerAccess | None = None
        self._closed = False
        self._gate = RequestGate()

    @property
    def client(self) -> WorkerClient:
        self._check_open()
        return WorkerClient(self, self.config, environment="DockerBackend")

    async def open(self, executable: str, container: str, python: str) -> None:
        script = await run_sync(worker_source)
        maximum = 6 * max(self.config.limits.max_transfer_bytes, self.config.max_output_bytes)
        await self._channel.start(
            [executable, "exec", "-i", container, python, "-I", "-u", "-c", script, "--exclusive"],
            timeout_seconds=self.config.startup_timeout_seconds,
            maximum=maximum + 65_536,
        )

    def owns(self, access: DockerAccess) -> bool:
        return self._mounted is access

    def mount(self, scope: PluginScope) -> WorkerClient:
        self._check_open()
        if self._mounted is not None:
            raise SandboxBusyError("Sandbox already has an active session")
        access = DockerAccess(self)
        self._mounted = access
        scope.effect(self._detach)
        return WorkerClient(access, self.config, environment="DockerBackend")

    async def exchange(
        self,
        request: Request,
        *,
        timeout_seconds: float,
        max_output_bytes: int,
        access: DockerAccess | None = None,
    ) -> ProcessOutput:
        async with self._gate.exclusive(request) as turn:
            self._check_open()
            if access is not None and access is not self._mounted:
                raise SandboxError("Sandbox session is closed")
            try:
                return await self._channel.request(
                    turn, timeout_seconds=timeout_seconds, maximum=max_output_bytes
                )
            except BaseException as error:
                await self.aclose()
                if isinstance(error, OSError) and not isinstance(error, TimeoutError):
                    raise SandboxError("Docker connection was lost") from error
                raise

    async def aclose(self) -> None:
        if not self._closed:
            self._closed = True
            await finish(self._channel.disconnect())

    def _detach(self) -> None:
        self._mounted = None

    def _check_open(self) -> None:
        if self._closed:
            raise SandboxError("Sandbox connection is closed")


class DockerAccess:
    def __init__(self, lease: DockerLease) -> None:
        self._lease = lease

    async def exchange(
        self, request: Request, *, timeout_seconds: float, max_output_bytes: int
    ) -> ProcessOutput:
        return await self._lease.exchange(
            request, timeout_seconds=timeout_seconds, max_output_bytes=max_output_bytes, access=self
        )

    async def aclose(self) -> None:
        if self._lease.owns(self):
            await self._lease.aclose()


@asynccontextmanager
async def exclusive_worker(
    executable: str, container: str, python: str, *, config: SandboxConfig
) -> AsyncGenerator[DockerLease]:
    lease = DockerLease(config)
    try:
        async with asyncio.timeout(config.startup_timeout_seconds):
            await lease.open(executable, container, python)
        yield lease
    finally:
        await lease.aclose()
