from dataclasses import replace

from harnessed.backends import Filesystem, Shell, WorkspaceExecutables
from harnessed.errors import ConfigError
from harnessed.kernel import PluginScope, PluginSpec
from harnessed.plugin import ExecutableInstaller, Plugin


class CustomWorkspace(Plugin, slot="workspace"):
    def __init__(self, *, filesystem: Filesystem | None = None, shell: Shell | None = None) -> None:
        super().__init__()
        if filesystem is None and shell is None:
            raise ConfigError("CustomWorkspace requires a filesystem or shell backend")
        self.filesystem = filesystem
        self.shell = shell

    async def setup(self, scope: PluginScope) -> None:
        if self.filesystem is not None:
            scope.provide(Filesystem, self.filesystem)
        if self.shell is not None:
            scope.provide(Shell, self.shell)
            scope.provide(ExecutableInstaller, WorkspaceExecutables(self.shell))

    def _as_plugin_spec(self) -> PluginSpec:
        keys = []
        if self.filesystem is not None:
            keys.append(Filesystem)
        if self.shell is not None:
            keys.extend((ExecutableInstaller, Shell))
        return replace(super()._as_plugin_spec(), provides=tuple(keys))
