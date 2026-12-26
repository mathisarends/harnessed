import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import replace
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from harnessed.errors import LifecycleError
from harnessed.filesystem import FilesystemBackend
from harnessed.kernel import PluginScope, PluginSpec, PluginState, run_sync
from harnessed.plugin import ExecutableInstaller, Plugin
from harnessed.shell import ShellBackend, WorkspaceExecutables
from harnessed.workspace import Directory
from harnessed.workspace.contribution import WorkspaceInputs

from .snapshot import materialize
from .transport import finish
from .types import (
    NetworkAccess,
    SandboxBackend,
    SandboxConfig,
    SandboxError,
    SandboxLimits,
    SandboxOptions,
    Workspace,
    WorkspaceMode,
    workspace_path,
)
from .workspace import export_file

logger = logging.getLogger(__name__)


class Sandbox(Plugin[SandboxOptions[Workspace | None]], slot="workspace"):
    _running = PluginState[SandboxBackend | None](lambda: None)

    def __init__(
        self,
        *,
        backend: Callable[[], SandboxBackend],
        workspace: Workspace | None = None,
        network: NetworkAccess = NetworkAccess.NONE,
        env: Mapping[str, str] = {},
        limits: SandboxLimits | None = None,
        max_output_bytes: int = 1_048_576,
        startup_timeout_seconds: float = 60.0,
    ) -> None:
        super().__init__(
            config=SandboxOptions[Workspace | None](
                workspace=workspace,
                network=network,
                env=dict(env),
                limits=limits if limits is not None else SandboxLimits(),
                max_output_bytes=max_output_bytes,
                startup_timeout_seconds=startup_timeout_seconds,
            )
        )
        self.backend_factory = backend

    @property
    def shell(self) -> ShellBackend:
        return self._backend().shell

    @property
    def filesystem(self) -> FilesystemBackend:
        return self._backend().filesystem

    async def setup(self, scope: PluginScope) -> None:
        root = scope[WorkspaceInputs].resolve(scope) if self.config.workspace is None else None
        backend = self.backend_factory()
        scope.effect(backend.aclose)
        startup = asyncio.create_task(self._start(backend, root))
        try:
            async with asyncio.timeout(self.config.startup_timeout_seconds):
                await asyncio.shield(startup)
        except BaseException as error:
            startup.cancel()
            await finish(asyncio.wait((startup,)))
            failure = None if startup.cancelled() else startup.exception()
            if failure is not None and failure is not error:
                logger.warning("The interrupted sandbox startup failed", exc_info=failure)
            raise
        self._running = backend
        scope.provide(ShellBackend, backend.shell)
        executables = WorkspaceExecutables(backend.shell, installs=True)
        scope.provide(ExecutableInstaller, executables)
        scope.provide(FilesystemBackend, backend.filesystem)

    async def _start(self, backend: SandboxBackend, root: Directory | None) -> None:
        if root is None:
            assert self.config.workspace is not None
            await backend.start(self._config_for(self.config.workspace))
            return
        temporary = TemporaryDirectory(prefix="harnessed-")
        try:
            path = Path(temporary.name)
            await run_sync(partial(materialize, root, path, self.config.limits))
            source = Workspace.copy_from(path, exclude=())
            await backend.start(self._config_for(source))
        finally:
            await run_sync(temporary.cleanup)

    def _config_for(self, source: Workspace) -> SandboxConfig:
        return SandboxConfig(
            workspace=source,
            network=self.config.network,
            env=self.config.env,
            limits=self.config.limits,
            max_output_bytes=self.config.max_output_bytes,
            startup_timeout_seconds=self.config.startup_timeout_seconds,
        )

    async def export(self, *, source: str, destination: str | Path) -> None:
        workspace_path(Path(source).as_posix())
        data = await self.filesystem.read_bytes(
            Path(source), limit=self.config.limits.max_transfer_bytes + 1
        )
        if len(data) > self.config.limits.max_transfer_bytes:
            raise SandboxError("Export exceeds max_transfer_bytes")
        await run_sync(partial(export_file, Path(destination), data))

    def _backend(self) -> SandboxBackend:
        if self.recipe is self:
            raise LifecycleError("Use session.plugin(sandbox) to reach a running sandbox")
        if self._running is None:
            raise LifecycleError("The sandbox has not started")
        return self._running

    def _as_plugin_spec(self) -> PluginSpec:
        spec = super()._as_plugin_spec()
        needs = spec.needs if self.config.workspace is not None else (*spec.needs, WorkspaceInputs)
        return replace(
            spec,
            needs=needs,
            provides=(ExecutableInstaller, FilesystemBackend, ShellBackend),
        )


__all__ = [
    "NetworkAccess",
    "Sandbox",
    "SandboxBackend",
    "SandboxConfig",
    "SandboxError",
    "SandboxLimits",
    "Workspace",
    "WorkspaceMode",
]
