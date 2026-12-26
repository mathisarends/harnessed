from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Generator, Iterable
from contextlib import AbstractAsyncContextManager, AsyncExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from itertools import chain
from typing import Any, Self, cast, overload
from uuid import uuid4
from weakref import ref

from .declarations import PluginBase
from .effects import Disposer, effect
from .events import Event, EventBus
from .hooks import HookFactory, ListenerFactory
from .inspection import ScopeSnapshot, inspect_scope
from .keys import Key as Key, MissingService, ServiceKey
from .plugin import PluginHandle, PluginLike, PluginRuntime, PluginStatus, as_plugin_spec
from .spec import PluginDependencyIssue, PluginSpec, awaits_provider

_current: ContextVar[Scope | None] = ContextVar("harnessed_scope", default=None)


class ScopeClosed(RuntimeError):
    pass


@dataclass(frozen=True, eq=False, slots=True)
class ServiceBindingRecord:
    value: Any
    owner: Scope
    binding_id: str = field(default_factory=lambda: uuid4().hex)


class _Scope:
    def __init__(self, parent: _Scope | None = None) -> None:
        self.parent = parent
        self.services: dict[ServiceKey[Any], list[ServiceBindingRecord]] = {}
        self.event_bus = EventBus(parent.event_bus if parent is not None else None)

    def add(self, key: ServiceKey[Any], binding: ServiceBindingRecord) -> None:
        self.services.setdefault(key, []).append(binding)

    def remove(self, key: ServiceKey[Any], binding: ServiceBindingRecord) -> None:
        bindings = self.services[key]
        bindings.remove(binding)
        if not bindings:
            del self.services[key]


class RegistrationState:
    def __init__(self, owner: Scope) -> None:
        self._owner = owner
        self._disposed = False

    @property
    def mount_id(self) -> str | None:
        handle = self._owner._handle
        return handle.mount_id if handle is not None else None

    @property
    def active(self) -> bool:
        return not self._disposed and self._owner._registrations_active()

    @contextmanager
    def activate(self) -> Generator[None, None, None]:
        with self._owner.activate():
            yield


class PluginScope:
    def __init__(self, owner: Scope) -> None:
        self._owner = owner

    def __getitem__[T](self, key: ServiceKey[T]) -> T:
        return self._owner[key]

    def __contains__(self, key: ServiceKey[Any]) -> bool:
        return key in self._owner

    @overload
    def get[T](self, key: ServiceKey[T]) -> T | None: ...

    @overload
    def get[T, D](self, key: ServiceKey[T], default: D) -> T | D: ...

    def get(self, key: ServiceKey[Any], default: Any = None) -> Any:
        return self._owner.get(key, default)

    @property
    def owner_name(self) -> str:
        return self._owner.owner_name

    async def enter[T](self, manager: AbstractAsyncContextManager[T]) -> T:
        return await self._owner.enter(manager)

    def effect(self, cleanup: Callable[[], object]) -> Disposer:
        return self._owner.effect(cleanup)

    def provide[T](self, key: ServiceKey[T], implementation: T) -> Disposer:
        return self._owner.provide(key, implementation)

    def register(self, install: Callable[[RegistrationState], Callable[[], object]]) -> Disposer:
        return self._owner.register(install)

    @overload
    def on[H](
        self, event: HookFactory[H], fn: None = None, *, prepend: bool = False, priority: int = 0
    ) -> H: ...

    @overload
    def on[C](
        self,
        event: ListenerFactory[C],
        fn: C,
        *,
        prepend: bool = False,
        priority: int = 0,
    ) -> Disposer: ...

    def on(
        self,
        event: HookFactory[Any] | ListenerFactory[Any],
        fn: Any = None,
        *,
        prepend: bool = False,
        priority: int = 0,
    ) -> Any:
        return self._owner.on(event, fn, prepend=prepend, priority=priority)

    async def dispatch[R](
        self, event: Event[R], *, default: Callable[[], R | Awaitable[R]] | None = None
    ) -> R:
        return await self._owner.dispatch(event, default=default)


class Scope:
    def __init__(self) -> None:
        self._scope = _Scope()
        self._runtime = PluginRuntime()
        self._stack = AsyncExitStack()
        self._closed = False
        self._handle: PluginHandle | None = None
        self._plugin_scope = PluginScope(self)

    @property
    def plugin_scope(self) -> PluginScope:
        return self._plugin_scope

    @classmethod
    def current(cls) -> Scope | None:
        return _current.get()

    def _new_owner(self, scope: _Scope | None = None) -> Self:
        owner = type(self)()
        owner._scope = self._scope if scope is None else scope
        owner._runtime = self._runtime
        return owner

    @contextmanager
    def activate(self) -> Generator[Self, None, None]:
        token = _current.set(self)
        try:
            yield self
        finally:
            _current.reset(token)

    def _check_open(self) -> None:
        if self._closed:
            raise ScopeClosed("This scope has been disposed")

    def _registrations_active(self) -> bool:
        if self._closed:
            return False
        if self._handle is None or self._handle.status == PluginStatus.ACTIVE:
            return True
        return Scope.current() is self

    def _binding[T](
        self, key: ServiceKey[T], *, exclude: PluginHandle | None = None
    ) -> ServiceBindingRecord:
        scope: _Scope | None = self._scope
        while scope is not None:
            for binding in reversed(scope.services.get(key, ())):
                handle = binding.owner._handle
                if exclude is not None and handle is exclude:
                    continue
                current = Scope.current()
                if handle is None or handle.status == PluginStatus.ACTIVE or handle is self._handle:
                    return binding
                if (
                    current is not None
                    and current._closed
                    and handle.status == PluginStatus.STOPPING
                ):
                    return binding
            scope = scope.parent
        raise MissingService(key)

    def __getitem__[T](self, key: ServiceKey[T]) -> T:
        return cast(T, self._binding(key).value)

    def __contains__(self, key: ServiceKey[Any]) -> bool:
        try:
            self._binding(key)
        except MissingService:
            return False
        return True

    @overload
    def get[T](self, key: ServiceKey[T]) -> T | None: ...

    @overload
    def get[T, D](self, key: ServiceKey[T], default: D) -> T | D: ...

    def get(self, key: ServiceKey[Any], default: Any = None) -> Any:
        try:
            return self[key]
        except MissingService:
            return default

    def register(self, install: Callable[[RegistrationState], Callable[[], Any]]) -> Disposer:
        self._check_open()
        registration = RegistrationState(self)
        cleanup = install(registration)
        dispose = effect(cleanup)

        async def remove() -> None:
            registration._disposed = True
            await dispose()

        return self.effect(remove)

    def provide[T](self, key: ServiceKey[T], implementation: T) -> Disposer:
        self._check_open()
        binding = ServiceBindingRecord(implementation, self)
        self._scope.add(key, binding)
        self._runtime.changed()

        def remove() -> None:
            self._scope.remove(key, binding)
            self._runtime.changed()

        return self.effect(remove)

    def extend(self) -> Self:
        self._check_open()
        child = self._new_owner(_Scope(self._scope))
        self.effect(child.aclose)
        return child

    async def install(
        self,
        plugins: Iterable[PluginLike],
        *,
        strict: bool = False,
        settle: bool = False,
    ) -> tuple[PluginHandle, ...]:
        specs = tuple(as_plugin_spec(value) for value in plugins)
        if strict:
            _check_declared_dependencies(specs, self)
        mounted, pending = await self._install_ready(specs)
        if pending and strict:
            for handle in reversed(mounted):
                await handle.aclose()
            missing = "; ".join(
                f"{spec.name}: {', '.join(k.__name__ for k in spec.needs if k not in self)}"
                for spec in pending
            )
            raise RuntimeError(f"Unresolved plugin dependencies (missing or cyclic): {missing}")
        try:
            for spec in pending:
                handle = await self.plugin(spec)
                mounted.append(handle)
            if settle:
                await self.settle()
        except BaseException:
            for handle in reversed(mounted):
                await handle.aclose()
            raise
        return tuple(mounted)

    async def plugin(self, spec: PluginLike) -> PluginHandle:
        self._check_open()
        spec = as_plugin_spec(spec)
        handle = self._runtime.retain(spec, self)
        retained = ref(handle)

        async def close_handle() -> None:
            current = retained()
            if current is not None:
                await current.aclose()

        self.effect(close_handle)
        try:
            if handle._signature() is not None:
                await handle._activate()
            return handle
        except BaseException:
            await handle.aclose()
            raise

    def effect(self, cleanup: Callable[[], Any]) -> Disposer:
        self._check_open()
        dispose = effect(cleanup)
        self._stack.push_async_callback(dispose)
        return dispose

    async def enter[T](self, manager: AbstractAsyncContextManager[T]) -> T:
        self._check_open()
        return await self._stack.enter_async_context(manager)

    @property
    def owner_name(self) -> str:
        return self._handle.name if self._handle is not None else f"Scope@{id(self):x}"

    def fork(self) -> Self:
        self._check_open()
        child = type(self)()
        child._scope = _Scope(self._scope)
        detach = self._runtime.follow_changes(child._runtime)
        child.effect(detach)
        return child

    @overload
    def on[H](
        self, event: HookFactory[H], fn: None = None, *, prepend: bool = False, priority: int = 0
    ) -> H: ...

    @overload
    def on[C](
        self,
        event: ListenerFactory[C],
        fn: C,
        *,
        prepend: bool = False,
        priority: int = 0,
    ) -> Disposer: ...

    def on(self, event, fn=None, *, prepend=False, priority=0):
        self._check_open()
        if not isinstance(event, type) or not issubclass(event, Event):
            raise TypeError("Listener keys must be Event classes")
        if fn is not None:
            return self.add_listener(event, fn, prepend=prepend, priority=priority)
        return event._hook(self, prepend=prepend, priority=priority)

    def add_listener[C: Callable[..., object]](
        self,
        event: ListenerFactory[C],
        callback: C,
        *,
        prepend: bool = False,
        priority: int = 0,
    ) -> Disposer:
        return self._event_bus.on(self, event, callback, prepend=prepend, priority=priority)

    @overload
    def hook[H](
        self, event: HookFactory[H], fn: None = None, *, prepend: bool = False, priority: int = 0
    ) -> H: ...

    @overload
    def hook[C](
        self,
        event: ListenerFactory[C],
        fn: C,
        *,
        prepend: bool = False,
        priority: int = 0,
    ) -> Disposer: ...

    def hook(self, event, fn=None, *, prepend=False, priority=0):
        return self.on(event, fn, prepend=prepend, priority=priority)

    async def dispatch[R](
        self, event: Event[R], *, default: Callable[[], R | Awaitable[R]] | None = None
    ) -> R:
        return await self._event_bus.dispatch(self, event, default=default)

    async def __aenter__(self) -> Self:
        self._check_open()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    def inspect_plugins(self) -> ScopeSnapshot:
        return inspect_scope(self)

    def plugin_diagnostics(self) -> tuple[PluginDependencyIssue, ...]:
        return self._runtime.diagnostics()

    async def install_available(self, plugins: Iterable[PluginLike]) -> tuple[PluginSpec, ...]:
        _, pending = await self._install_ready(plugins, partial=True)
        return tuple(pending)

    @property
    def _event_bus(self) -> EventBus:
        return self._scope.event_bus

    def active_plugins[P: PluginBase](self, kind: type[P]) -> tuple[P, ...]:
        return self._runtime.activations(kind)

    async def settle(self) -> None:
        runtime = self._runtime
        if asyncio.current_task() is runtime.task:
            return
        if runtime.dirty:
            runtime.changed()
        while runtime.task is not None and not runtime.task.done():
            await asyncio.shield(runtime.task)
        if runtime.errors:
            errors, runtime.errors = runtime.errors, []
            raise ExceptionGroup("Plugin composition failed", errors)

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        await self._stack.aclose()

    async def _install_ready(
        self, plugins: Iterable[PluginLike], *, partial: bool = False
    ) -> tuple[list[PluginHandle], list[PluginSpec]]:
        pending = [as_plugin_spec(spec) for spec in plugins]
        mounted: list[PluginHandle] = []
        available = None if partial else self.__contains__
        try:
            while pending:
                progress = False
                for spec in tuple(pending):
                    if self._needs_met(spec) and not awaits_provider(spec, pending, available):
                        handle = await self.plugin(spec)
                        mounted.append(handle)
                        pending.remove(spec)
                        progress = True
                if progress:
                    continue
                if partial:
                    break
                unblocked = next((spec for spec in pending if self._needs_met(spec)), None)
                if unblocked is None:
                    break
                handle = await self.plugin(unblocked)
                mounted.append(handle)
                pending.remove(unblocked)
            if partial:
                await self.settle()
        except BaseException:
            for handle in reversed(mounted):
                await handle.aclose()
            raise
        return mounted, pending

    def _needs_met(self, spec: PluginSpec) -> bool:
        return all(key in self for key in spec.needs)


def _check_declared_dependencies(specs: tuple[PluginSpec, ...], scope: Scope) -> None:
    pending = list(specs)
    available = {key for key in chain.from_iterable(spec.needs for spec in specs) if key in scope}
    while pending:
        ready = [spec for spec in pending if set(spec.needs) <= available]
        if not ready:
            promised = set(chain.from_iterable(spec.provides for spec in pending))
            needed = chain.from_iterable(spec.needs for spec in pending)
            if all(key in available or key in promised for key in needed):
                names = ", ".join(spec.name for spec in pending)
                raise RuntimeError(f"Unresolved plugin dependencies (cyclic): {names}")
            return
        if any(not spec.provides for spec in ready):
            return
        for spec in ready:
            available.update(spec.provides)
            pending.remove(spec)
