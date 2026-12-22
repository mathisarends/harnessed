from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import IntEnum
from functools import partial
from typing import TYPE_CHECKING, Any, Generic, Protocol, Self, TypeVar, cast, overload

from .di import BindingPlan, binding_plan
from .effects import Disposer, resolve
from .hooks import (
    HookFactory,
    ListenerFactory,
    ObserverCallback,
    ObserverFactory,
    ObserverHook,
    WaterfallCallback,
    WaterfallFactory,
    WaterfallHook,
)

if TYPE_CHECKING:
    from .plugin import PluginHandle
    from .scope import Scope

logger = logging.getLogger(__name__)

_Result = TypeVar("_Result")


# smelt: ignore-next[typing/prefer-inline-type-parameters] -- Results stay invariant.
class Event(Generic[_Result]):  # noqa: UP046 -- Invariance keeps the result contract fixed.
    @classmethod
    def _callback(cls, callback: Any) -> Any:  # noqa: ANN401 -- Subclasses define callback signatures.
        return callback

    @classmethod
    def _hook(
        cls, owner: Scope | None = None, *, prepend: bool = False, priority: int = 0
    ) -> ObserverHook[Self, _Result] | WaterfallHook[Self, _Result]:
        return ObserverHook(cls, owner, prepend=prepend, priority=priority)


class Priority(IntEnum):
    GUARD = -100
    DEFAULT = 0
    OBSERVE = 100


class Emit(Event[None]):
    @classmethod
    def _callback(cls, callback: ObserverCallback[Self, None]) -> ObserverCallback[Self, None]:
        return callback

    @classmethod
    def _hook(
        cls, owner: Scope | None = None, *, prepend: bool = False, priority: int = 0
    ) -> ObserverHook[Self, None]:
        return ObserverHook(cls, owner, prepend=prepend, priority=priority)


@dataclass(frozen=True, slots=True)
class PluginFailed(Emit):
    plugin: str
    error: Exception


@dataclass(frozen=True, slots=True)
class PluginActivated(Emit):
    handle: PluginHandle


class Bail[R](Event[R | None]):
    @classmethod
    def _callback(
        cls, callback: ObserverCallback[Self, R | None]
    ) -> ObserverCallback[Self, R | None]:
        return callback

    @classmethod
    def _hook(
        cls, owner: Scope | None = None, *, prepend: bool = False, priority: int = 0
    ) -> ObserverHook[Self, R | None]:
        return ObserverHook(cls, owner, prepend=prepend, priority=priority)


class Waterfall[R](Event[R]):
    @classmethod
    def _callback(cls, callback: WaterfallCallback[Self, R]) -> WaterfallCallback[Self, R]:
        return callback

    @classmethod
    def _hook(
        cls, owner: Scope | None = None, *, prepend: bool = False, priority: int = 0
    ) -> WaterfallHook[Self, R]:
        return WaterfallHook(cls, owner, prepend=prepend, priority=priority)


class Parallel(Event[None]):
    @classmethod
    def _callback(cls, callback: ObserverCallback[Self, None]) -> ObserverCallback[Self, None]:
        return callback

    @classmethod
    def _hook(
        cls, owner: Scope | None = None, *, prepend: bool = False, priority: int = 0
    ) -> ObserverHook[Self, None]:
        return ObserverHook(cls, owner, prepend=prepend, priority=priority)


@dataclass(frozen=True, slots=True)
class HookInvocation:
    event: type[Event[Any]]
    registered_event: type[Event[Any]]
    callback: Callable[..., object]
    owner_name: str
    priority: int


class HookInstrumentation(Protocol):
    """Bracket an eligible callback without altering dispatch or its result."""

    def invoke(self, scope: Scope, invocation: HookInvocation) -> AbstractContextManager[None]:
        """Bracket one callback invocation without changing its result or exception."""
        ...


@dataclass(eq=False, slots=True)
class _Listener:  # smelt: ignore[modeling/missing-dataclass-option] -- Live flag read by dispatch.
    event: type[Event[Any]]
    callback: Callable[..., object]
    owner: Scope
    plan: BindingPlan
    priority: int = 0
    active: bool = True


class EventBus:
    def __init__(self, parent: EventBus | None = None) -> None:
        self.parent = parent
        self.listeners: list[_Listener] = []

    def on[C: Callable[..., object]](
        self,
        owner: Scope,
        event: ListenerFactory[C],
        callback: C,
        *,
        prepend: bool = False,
        priority: int = 0,
    ) -> Disposer:
        if not isinstance(event, type) or not issubclass(event, Event):
            raise TypeError("Listener keys must be Event classes")
        owner._check_open()
        if not isinstance(priority, int) or isinstance(priority, bool):
            raise TypeError("Listener priority must be an integer")
        listener = _Listener(event, callback, owner, binding_plan(callback), priority)
        logger.debug(
            "Registered %s listener with owner %r at priority %d", event.__name__, owner, priority
        )
        if prepend:
            self.listeners.insert(0, listener)
        else:
            self.listeners.append(listener)

        def remove() -> None:
            listener.active = False
            self.listeners.remove(listener)

        return owner.effect(remove)

    async def dispatch[R](
        self,
        scope: Scope,
        event: Event[R],
        *,
        default: Callable[[], R | Awaitable[R]] | None = None,
    ) -> R:
        listeners = self.matching(event)
        invoke = partial(
            _invoke, scope=scope, instrumentation=scope.get(HookInstrumentation), kind=type(event)
        )
        match event:
            case Waterfall():
                result = await _waterfall(listeners, event, invoke, default=default)
                return cast(R, result)
            case Parallel():
                async with asyncio.TaskGroup() as group:
                    for listener in listeners:
                        group.create_task(invoke(listener, event))
                return cast(R, None)
            case _:
                for listener in listeners:
                    result = await invoke(listener, event)
                    if isinstance(event, Bail) and result is not None:
                        return cast(R, result)
                return cast(R, None)

    def matching(self, event: Event[Any]) -> list[_Listener]:
        inherited = self.parent.matching(event) if self.parent is not None else []
        return sorted(
            [
                *inherited,
                *(
                    listener
                    for listener in tuple(self.listeners)
                    if isinstance(event, listener.event) and listener.owner._registrations_active()
                ),
            ],
            key=lambda listener: listener.priority,
        )


async def _invoke(
    listener: _Listener,
    *args: object,
    scope: Scope,
    instrumentation: HookInstrumentation | None,
    kind: type[Event[Any]],
) -> object:
    if not _listening(listener):
        return None
    with listener.owner.activate():
        if instrumentation is None:
            bound = listener.plan.bind(scope, args)
            return await resolve(listener.callback(*bound.args, **bound.kwargs))
        invocation = HookInvocation(
            kind,
            listener.event,
            listener.callback,
            listener.owner.owner_name,
            listener.priority,
        )
        with instrumentation.invoke(scope, invocation):
            bound = listener.plan.bind(scope, args)
            return await resolve(listener.callback(*bound.args, **bound.kwargs))


def _listening(listener: _Listener) -> bool:
    return listener.active and listener.owner._registrations_active()


async def _waterfall(
    listeners: list[_Listener],
    event: Event[Any],
    invoke: Callable[..., Awaitable[object]],
    *,
    default: Callable[[], object] | None,
) -> object:
    async def chain(index: int) -> object:
        while index < len(listeners) and not _listening(listeners[index]):
            index += 1
        if index == len(listeners):
            if default is None:
                raise RuntimeError(f"No terminal handler for {type(event).__name__}")
            return await resolve(default())
        called = False

        async def next_() -> object:
            nonlocal called
            if called:
                raise RuntimeError("A waterfall continuation can only be called once")
            called = True
            return await chain(index + 1)

        return await invoke(listeners[index], event, next_)

    return await chain(0)


@overload
def on[H](event: HookFactory[H], *, prepend: bool = False, priority: int = 0) -> H: ...


@overload
def on[E, R](
    event: ObserverFactory[E, R],
    other: ObserverFactory[E, R],
    *events: ObserverFactory[E, R],
    prepend: bool = False,
    priority: int = 0,
) -> ObserverHook[E, R]: ...


@overload
def on[E, R](
    event: WaterfallFactory[E, R],
    other: WaterfallFactory[E, R],
    *events: WaterfallFactory[E, R],
    prepend: bool = False,
    priority: int = 0,
) -> WaterfallHook[E, R]: ...


def on(
    event: object,
    *events: object,
    prepend: bool = False,
    priority: int = 0,
) -> object:
    if not isinstance(priority, int) or isinstance(priority, bool):
        raise TypeError("Listener priority must be an integer")

    hooks: list[Callable[[Callable[..., object]], object]] = []
    for key in (event, *events):
        if not isinstance(key, type) or not issubclass(key, Event):
            raise TypeError("Hook keys must be Event classes")
        hooks.append(key._hook(prepend=prepend, priority=priority))
    if any(isinstance(declaration, WaterfallHook) for declaration in hooks) and not all(
        isinstance(declaration, WaterfallHook) for declaration in hooks
    ):
        raise TypeError("Shared hooks cannot mix observer and waterfall events")
    if not events:
        return hooks[0]

    def decorate[C: Callable[..., object]](callback: C) -> C:
        for declaration in hooks:
            declaration(callback)
        return callback

    return decorate
