from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from functools import partial

from harnessed.backends.docker import DockerCommands, DockerRuntime, DockerSandboxRef
from harnessed.errors import SandboxError
from harnessed.sandbox import (
    NetworkAccess,
    SandboxConfig,
    SandboxLimits,
    Workspace,
    WorkspaceMode,
    WorkspaceSnapshot,
)

from .instance import DockerSandboxInstance
from .sandbox import Sandbox

_DEFAULT_COMMANDS = DockerCommands()


class DockerSandbox(Sandbox):
    def __init__(
        self,
        *,
        image: str,
        workspace: Workspace | None = None,
        network: NetworkAccess = NetworkAccess.NONE,
        env: Mapping[str, str] = {},
        limits: SandboxLimits | None = None,
        max_output_bytes: int = 1_048_576,
        startup_timeout_seconds: float = 60.0,
        commands: DockerCommands = _DEFAULT_COMMANDS,
    ) -> None:
        self._runtime_factory = partial(DockerRuntime, image=image, commands=commands)
        super().__init__(
            backend=self._runtime_factory,
            workspace=workspace,
            network=network,
            env=env,
            limits=limits,
            max_output_bytes=max_output_bytes,
            startup_timeout_seconds=startup_timeout_seconds,
        )

    @asynccontextmanager
    async def temporary(self) -> AsyncGenerator[DockerSandboxInstance]:
        backend = self._runtime_factory()
        config = self._managed_config()
        async with backend.temporary(config) as ref, backend.connect(ref, config) as lease:
            yield DockerSandboxInstance(ref, lease)

    async def create(self) -> DockerSandboxRef:
        backend = self._runtime_factory()
        return await backend.provision(self._managed_config(), None)

    @asynccontextmanager
    async def connect(self, ref: DockerSandboxRef) -> AsyncGenerator[DockerSandboxInstance]:
        backend = self._runtime_factory()
        async with backend.connect(ref, self._managed_config()) as lease:
            yield DockerSandboxInstance(ref, lease)

    async def restore(self, snapshot: WorkspaceSnapshot) -> DockerSandboxRef:
        if self._managed_config().workspace.mode is WorkspaceMode.MOUNT:
            raise SandboxError("Cannot restore into a mounted host directory")
        if len(snapshot.data) > self.config.limits.archive_bytes:
            raise SandboxError("Workspace snapshot exceeds byte limit")
        backend = self._runtime_factory()
        return await backend.provision(self._managed_config(), snapshot)

    async def remove(self, ref: DockerSandboxRef) -> None:
        backend = self._runtime_factory()
        await backend.remove(ref, self._managed_config())

    def _managed_config(self) -> SandboxConfig:
        workspace = self.config.workspace
        return self.config_for(workspace if workspace is not None else Workspace.empty())
