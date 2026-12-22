from abc import ABC, abstractmethod
from enum import StrEnum

from harnessed.errors import SandboxError
from harnessed.filesystem import FilesystemBackend
from harnessed.integrations.sandbox.types import SandboxConfig
from harnessed.shell import ShellBackend

from .client import WorkerClient
from .process import ProcessOutput
from .worker import Request


class RuntimeState(StrEnum):
    NEW = "new"
    STARTING = "starting"
    READY = "ready"
    CLOSED = "closed"


class WorkerRuntime(ABC):
    """Internal lifecycle for runtimes that use the bundled worker transport."""

    def __init__(self) -> None:
        self._state = RuntimeState.NEW
        self._client: WorkerClient | None = None

    @property
    def shell(self) -> ShellBackend:
        return self._services()

    @property
    def filesystem(self) -> FilesystemBackend:
        return self._services()

    @abstractmethod
    async def start(self, config: SandboxConfig) -> None:
        """Start and verify the isolated worker before marking its services ready."""
        ...

    @abstractmethod
    async def exchange(
        self, request: Request, *, timeout_seconds: float, max_output_bytes: int
    ) -> ProcessOutput:
        """Run one worker exchange within the timeout in seconds and output byte limit."""
        ...

    @abstractmethod
    async def aclose(self) -> None:
        """Idempotently stop the worker and invalidate its services after cleanup."""
        ...

    def _begin_start(self, config: SandboxConfig) -> WorkerClient:
        if self._state is not RuntimeState.NEW:
            raise SandboxError(f"Sandbox cannot start from state {self._state}")
        self._state = RuntimeState.STARTING
        self._client = self._create_client(config)
        return self._client

    def _create_client(self, config: SandboxConfig) -> WorkerClient:
        return WorkerClient(self, config)

    def _services(self) -> WorkerClient:
        if self._state is not RuntimeState.READY or self._client is None:
            raise SandboxError(f"Sandbox is not ready: {self._state}")
        return self._client

    def _mark_ready(self) -> None:
        if self._state is not RuntimeState.STARTING:
            raise SandboxError(f"Sandbox stopped during startup: {self._state}")
        self._state = RuntimeState.READY
