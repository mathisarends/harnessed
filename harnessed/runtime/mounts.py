import asyncio
from collections.abc import Generator, Iterator
from typing import Any

from harnessed.events.registry import EventClass, EventRegistry
from harnessed.kernel import PluginHandle, Scope
from harnessed.plugin import Plugin, plugin_events
from harnessed.prompts.delivery import runtime_sections
from harnessed.tools import ToolRegistry


class PluginMount:
    """A single activation request. Context exit releases the handle it acquired."""

    def __init__(self, scope: Scope, registry: EventRegistry, plugin: Plugin) -> None:
        if not isinstance(plugin, Plugin):
            raise TypeError("Expected a Plugin instance")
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
                self._registry.release(plugin_events(self._plugin))

    async def _open(self) -> PluginHandle:
        if self._started:
            raise RuntimeError("A mount request can only be opened once")
        self._started = True
        contribution = self._plugin.prompt_contribution()
        spec = runtime_sections(self._plugin, contribution)
        events = plugin_events(self._plugin)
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
            # Roll back the mount on failed activation or caller cancellation.
            try:
                await handle.aclose()
            finally:
                self._registry.release(events)
            raise
        return handle


class SessionMounts:
    """Named mounts that a plugin adds to and removes from the session it runs in.

    Plugins receive this service instead of the Session. The session owns every
    mount, so closing the session removes those a plugin left behind. A mount
    behaves like ``session.mount(plugin)``: its tools reach the next model request
    and its instructions join the system prompt.
    """

    def __init__(self, scope: Scope, registry: EventRegistry) -> None:
        self._scope = scope
        self._registry = registry
        self._handles: dict[str, PluginHandle] = {}
        self._events: dict[str, tuple[EventClass, ...]] = {}
        self._changing = asyncio.Lock()

    def __contains__(self, name: object) -> bool:
        return name in self._handles

    def __iter__(self) -> Iterator[str]:
        return iter(tuple(self._handles))

    async def mount(self, name: str, plugin: Plugin) -> PluginHandle:
        """Mount ``plugin`` under an unused name; a failed setup leaves nothing mounted."""
        async with self._changing:
            if name in self._handles:
                raise ValueError(f"A plugin is already mounted as {name!r}")
            handle = await PluginMount(self._scope, self._registry, plugin)
            self._handles[name] = handle
            self._events[name] = plugin_events(plugin)
            return handle

    async def unmount(self, name: str) -> None:
        """Remove the named mount with its tools, hooks, services, instructions and events.

        Its event tags become free, so a new version of the plugin can declare them.
        """
        async with self._changing:
            handle = self._handles.pop(name, None)
            if handle is None:
                raise LookupError(f"No plugin is mounted as {name!r}")
            try:
                await handle.aclose()
            finally:
                self._registry.release(self._events.pop(name))
