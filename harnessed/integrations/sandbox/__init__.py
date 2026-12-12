from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from harnessed.kernel import Key, PluginScope, run_sync
from harnessed.plugins.filesystem import FileSystemBackend
from harnessed.plugins.shell import ShellBackend
from harnessed.runtime.plugin import Plugin
from harnessed.tools.workspace import SANDBOX_SHELL

from .process import finish
from .types import (
    NetworkAccess,
    SandboxBackend,
    SandboxConfig,
    SandboxError,
    SandboxLimits,
    Workspace,
    WorkspaceMode,
    workspace_path,
)
from .workspace import export_file

if TYPE_CHECKING:
    from harnessed.runtime.session import Session


class SandboxServices(NamedTuple):
    """Ready services owned by one sandbox mount in one session."""

    shell: ShellBackend
    file_system: FileSystemBackend


class Sandbox(Plugin[SandboxConfig], slot="workspace"):
    """Own a fresh backend and publish filesystem/shell services for each mount.

    backend is a synchronous factory, never a running shared resource. It is
    invoked once per mount and again for a dependency restart. No tool is exposed
    until the application explicitly installs its tool plugins.
    """

    def __init__(
        self,
        *,
        backend: Callable[[], SandboxBackend],
        workspace: Workspace,
        network: NetworkAccess = NetworkAccess.NONE,
        env: dict[str, str] | None = None,
        limits: SandboxLimits | None = None,
        max_output_bytes: int = 1_048_576,
        startup_timeout_seconds: float = 60.0,
    ) -> None:
        super().__init__(
            config=SandboxConfig(
                workspace=workspace,
                network=network,
                env=dict(env if env is not None else {}),
                limits=limits if limits is not None else SandboxLimits(),
                max_output_bytes=max_output_bytes,
                startup_timeout_seconds=startup_timeout_seconds,
            )
        )
        self.backend_factory = backend
        self._services_key = Key[SandboxServices]("sandbox services")

    async def setup(self, scope: PluginScope) -> None:
        backend = self.backend_factory()
        scope.effect(backend.aclose)
        startup = asyncio.create_task(backend.start(self.config))
        try:
            async with asyncio.timeout(self.config.startup_timeout_seconds):
                await asyncio.shield(startup)
        except BaseException:
            startup.cancel()
            # Drain failed startup without replacing the original setup error or cancellation.
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await finish(startup)
            raise
        services = SandboxServices(backend.shell, backend.file_system)
        # Every session mount of one recipe shares the recipe's private service key.
        scope.provide(self.recipe._services_key, services)  # noqa: SLF001
        scope.provide(ShellBackend, services.shell)
        scope.provide(SANDBOX_SHELL, services.shell)
        scope.provide(FileSystemBackend, services.file_system)

    def services(self, session: Session) -> SandboxServices:
        """Resolve this recipe's ready shell and file_system in the selected live session."""
        # The recipe is another Sandbox instance; its key stays private to this class.
        return session.scope[self.recipe._services_key]  # noqa: SLF001

    async def export(self, session: Session, *, source: str, destination: str | Path) -> None:
        """Export one bounded binary file through this recipe's live session mount."""
        file_system = self.services(session).file_system
        workspace_path(Path(source).as_posix())
        data = await file_system.read_bytes(
            Path(source), limit=self.config.limits.max_transfer_bytes + 1
        )
        if len(data) > self.config.limits.max_transfer_bytes:
            raise SandboxError("Export exceeds max_transfer_bytes")
        await run_sync(partial(export_file, Path(destination), data))


__all__ = [
    "NetworkAccess",
    "Sandbox",
    "SandboxBackend",
    "SandboxConfig",
    "SandboxError",
    "SandboxLimits",
    "SandboxServices",
    "Workspace",
    "WorkspaceMode",
]
