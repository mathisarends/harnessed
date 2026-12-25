from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import replace
from functools import wraps

from harnessed.errors import DeclarationError
from harnessed.kernel import Key, PluginSpec, Scope, as_plugin_spec
from harnessed.plugin import Plugin
from harnessed.workspace import Directory
from harnessed.workspace.contribution import WorkspaceInputs


def workspace_specs(plugins: tuple[Plugin, ...], scope: Scope) -> tuple[PluginSpec, ...]:
    sources: list[Key[Directory]] = []
    specs: list[PluginSpec] = []
    for plugin in plugins:
        spec = as_plugin_spec(plugin)
        if type(plugin).workspace is not Plugin.workspace:
            key = Key[Directory](spec.name)
            sources.append(key)
            spec = _contributor(spec, key)
        specs.append(spec)
    scope.provide(WorkspaceInputs, WorkspaceInputs(tuple(sources)))
    if sources and not any(WorkspaceInputs in spec.needs for spec in specs):
        raise DeclarationError(
            "Plugin.workspace() requires a sandbox without an explicit workspace"
        )
    for index, spec in enumerate(specs):
        if WorkspaceInputs in spec.needs:
            specs[index] = replace(spec, needs=(*spec.needs, *sources))
    return tuple(specs)


def _contributor(spec: PluginSpec, key: Key[Directory]) -> PluginSpec:
    @wraps(spec.factory)
    async def mount(scope: Scope, *args: object, **kwargs: object) -> AsyncGenerator[object, None]:
        async with asynccontextmanager(spec.factory)(scope, *args, **kwargs) as instance:
            assert isinstance(instance, Plugin)
            directory = instance.workspace()
            if not isinstance(directory, Directory):
                raise DeclarationError(f"{spec.name}.workspace() must return a Directory")
            scope.provide(key, directory)
            yield instance

    return replace(spec, factory=mount, provides=(*spec.provides, key))
