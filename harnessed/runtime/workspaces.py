from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import replace
from functools import wraps

from harnessed.errors import DeclarationError
from harnessed.kernel import Key, PluginSpec, Scope, as_plugin_spec
from harnessed.plugin import Plugin
from harnessed.workspace import Directory
from harnessed.workspace.contribution import WorkspaceInputs, WorkspaceSource


def workspace_specs(plugins: tuple[Plugin, ...], scope: Scope) -> tuple[PluginSpec, ...]:
    sources: list[Key[WorkspaceSource]] = []
    specs: list[PluginSpec] = []
    for plugin in plugins:
        spec = as_plugin_spec(plugin)
        if type(plugin).workspace is not Plugin.workspace:
            key = Key[WorkspaceSource](spec.name)
            sources.append(key)
            spec = _contributor(spec, key, scope)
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


def _contributor(spec: PluginSpec, key: Key[WorkspaceSource], session: Scope) -> PluginSpec:
    @wraps(spec.factory)
    async def mount(scope: Scope, *args: object, **kwargs: object) -> AsyncGenerator[object, None]:
        async with asynccontextmanager(spec.factory)(scope, *args, **kwargs) as instance:
            assert isinstance(instance, Plugin)
            if key not in session:
                _publish(instance, key, session, activation=scope)
            yield instance

    return replace(spec, factory=mount, provides=(*spec.provides, key))


def _publish(
    instance: Plugin, key: Key[WorkspaceSource], session: Scope, *, activation: Scope
) -> None:
    directory = instance.workspace()
    if not isinstance(directory, Directory):
        raise DeclarationError(f"{key.name}.workspace() must return a Directory")
    source = WorkspaceSource(directory)
    withdraw = session.provide(key, source)

    async def withdraw_pending() -> None:
        if source.pending:
            await withdraw()

    activation.effect(withdraw_pending)
