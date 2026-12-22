from collections.abc import Mapping
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Annotated, NamedTuple

from pydantic import Field

from harnessed.errors import ConfigError
from harnessed.filesystem import FilesystemBackend, LocalFilesystem
from harnessed.kernel import PluginScope, PluginSpec, run_sync
from harnessed.plugin import ExecutableInstaller, Plugin, PluginConfig
from harnessed.shell import LocalShell, ShellBackend, WorkspaceExecutables


class _EnvironmentVariable(NamedTuple):
    name: str
    value: str


class LocalWorkspaceConfig(PluginConfig):
    root: Path
    env: tuple[_EnvironmentVariable, ...] | None = None
    max_output_bytes: Annotated[int, Field(ge=256)] = 1_048_576


class LocalWorkspace(Plugin[LocalWorkspaceConfig], slot="workspace"):
    def __init__(
        self,
        root: str | Path = ".",
        *,
        env: Mapping[str, str] | None = None,
        max_output_bytes: int = 1_048_576,
    ) -> None:
        variables = (
            None if env is None else tuple(_EnvironmentVariable(k, v) for k, v in env.items())
        )
        super().__init__(
            config=LocalWorkspaceConfig(
                root=Path(root),
                env=variables,
                max_output_bytes=max_output_bytes,
            )
        )

    async def setup(self, scope: PluginScope) -> None:
        files = await run_sync(partial(LocalFilesystem, self.config.root))
        shell = LocalShell(
            root=files.root,
            env=dict(self.config.env) if self.config.env is not None else None,
            max_output_bytes=self.config.max_output_bytes,
        )
        scope.provide(FilesystemBackend, files)
        scope.provide(ShellBackend, shell)
        scope.provide(ExecutableInstaller, WorkspaceExecutables(shell))

    def _as_plugin_spec(self) -> PluginSpec:
        return replace(
            super()._as_plugin_spec(),
            provides=(ExecutableInstaller, FilesystemBackend, ShellBackend),
        )


class CustomWorkspace(Plugin, slot="workspace"):
    def __init__(
        self, *, filesystem: FilesystemBackend | None = None, shell: ShellBackend | None = None
    ) -> None:
        super().__init__()
        if filesystem is None and shell is None:
            raise ConfigError("CustomWorkspace requires a filesystem or shell backend")
        self.filesystem = filesystem
        self.shell = shell

    async def setup(self, scope: PluginScope) -> None:
        if self.filesystem is not None:
            scope.provide(FilesystemBackend, self.filesystem)
        if self.shell is not None:
            scope.provide(ShellBackend, self.shell)
            scope.provide(ExecutableInstaller, WorkspaceExecutables(self.shell))

    def _as_plugin_spec(self) -> PluginSpec:
        keys = []
        if self.filesystem is not None:
            keys.append(FilesystemBackend)
        if self.shell is not None:
            keys.extend((ExecutableInstaller, ShellBackend))
        return replace(super()._as_plugin_spec(), provides=tuple(keys))
