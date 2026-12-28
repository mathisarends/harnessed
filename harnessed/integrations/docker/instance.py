from dataclasses import replace
from pathlib import Path

from harnessed.filesystem import Filesystem
from harnessed.integrations.sandbox import (
    SandboxConfig,
    WorkspaceSnapshot,
    capture_workspace,
    export_workspace,
)
from harnessed.integrations.sandbox.transport import WorkerClient
from harnessed.kernel import PluginScope, PluginSpec, PluginState
from harnessed.plugin import ExecutableInstaller, Plugin
from harnessed.shell import Shell, WorkspaceExecutables

from .lease import DockerLease
from .lifecycle import DockerSandboxRef


class DockerSandboxInstance(Plugin[SandboxConfig], slot="workspace"):
    _mounted = PluginState[WorkerClient | None](lambda: None)

    def __init__(self, ref: DockerSandboxRef, lease: DockerLease) -> None:
        super().__init__(config=lease.config)
        self._ref = ref
        self._lease = lease

    @property
    def ref(self) -> DockerSandboxRef:
        return self._ref

    @property
    def shell(self) -> Shell:
        return self._client()

    @property
    def filesystem(self) -> Filesystem:
        return self._client()

    async def setup(self, scope: PluginScope) -> None:
        client = self._lease.mount(scope)
        self._mounted = client
        scope.provide(Shell, client)
        scope.provide(Filesystem, client)
        executables = WorkspaceExecutables(client, installs=True)
        scope.provide(ExecutableInstaller, executables)

    async def snapshot(self) -> WorkspaceSnapshot:
        return await capture_workspace(self.filesystem)

    async def export(self, *, source: str, destination: str | Path) -> None:
        await export_workspace(
            self.filesystem, self.config.limits, source=source, destination=destination
        )

    def _client(self) -> WorkerClient:
        if self.recipe is self:
            return self._lease.client
        assert self._mounted is not None
        return self._mounted

    def _as_plugin_spec(self) -> PluginSpec:
        spec = super()._as_plugin_spec()
        return replace(spec, provides=(ExecutableInstaller, Filesystem, Shell))
