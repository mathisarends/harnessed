import asyncio
from collections.abc import Generator, Iterator
from dataclasses import dataclass
from typing import Any

from harnessed.errors import DeclarationError, LifecycleError, NotFoundError, PluginConflict
from harnessed.events.registry import EventClass, EventRegistry
from harnessed.kernel import PluginHandle, Scope
from harnessed.plugin import Plugin
from harnessed.prompts.delivery import runtime_sections
from harnessed.tools import ToolRegistry


class PluginMount:
    def __init__(self, scope: Scope, registry: EventRegistry, plugin: Plugin) -> None:
        if not isinstance(plugin, Plugin):
            raise DeclarationError("Expected a Plugin instance")
        self._scope = scope
        self._registry = registry
        self._plugin = plugin
        self._started = False
        self._owned: PluginHandle | None = None

    def __await__(self) -> Generator[Any, None, PluginHandle]:
        return self._open().__await__()

    async def __aenter__(self) -> PluginHandle:
        handle = await self._open()
        self._owned = handle
        return handle

    async def __aexit__(self, *_exc: object) -> None:
        if self._owned is not None:
            try:
                await self._owned.aclose()
            finally:
                self._registry.release(type(self._plugin).emits)

    async def _open(self) -> PluginHandle:
        if type(self._plugin).workspace is not Plugin.workspace:
            raise DeclarationError("Configure workspace contributions before opening the session")
        if self._started:
            raise LifecycleError("A mount request can only be opened once")
        self._started = True
        contribution = self._plugin.prompt_contribution()
        spec = runtime_sections(self._plugin, contribution)
        events = type(self._plugin).emits
        self._registry.register(events)
        try:
            handle = await self._scope.plugin(spec)
        except BaseException:
            self._registry.release(events)
            raise
        try:
            await self._scope.settle()
            self._scope[ToolRegistry].validate_references()
        except BaseException:
            try:
                await handle.aclose()
            finally:
                self._registry.release(events)
            raise
        return handle


class SessionMounts:
    def __init__(self, scope: Scope, registry: EventRegistry) -> None:
        self._scope = scope
        self._registry = registry
        self._mounts: dict[str, _MountedPlugin] = {}
        self._changing = asyncio.Lock()

    def __contains__(self, name: object) -> bool:
        return name in self._mounts

    def __iter__(self) -> Iterator[str]:
        return iter(tuple(self._mounts))

    async def mount(self, name: str, plugin: Plugin) -> PluginHandle:
        async with self._changing:
            if name in self._mounts:
                raise PluginConflict(f"A plugin is already mounted as {name!r}")
            handle = await PluginMount(self._scope, self._registry, plugin)
            self._mounts[name] = _MountedPlugin(handle, type(plugin).emits)
            return handle

    async def unmount(self, name: str) -> None:
        async with self._changing:
            mounted = self._mounts.pop(name, None)
            if mounted is None:
                raise NotFoundError(f"No plugin is mounted as {name!r}")
            try:
                await mounted.handle.aclose()
            finally:
                self._registry.release(mounted.events)


@dataclass(frozen=True, slots=True)
class _MountedPlugin:
    handle: PluginHandle
    events: tuple[EventClass, ...]
