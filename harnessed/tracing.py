import functools
import inspect
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Protocol, cast, override

from .errors import DeclarationError
from .kernel import HookInvocation, PluginScope, Scope


class Span(Protocol):
    """Runtime span attributes may include typed request, usage and result values.

    Exporters decide whether to capture content; the default tracer discards it
    without serialization. Scalar attributes describe IDs, outcomes and timing.
    """

    def set_attribute(self, name: str, value: object) -> None:
        """Attach a typed value; the exporter decides whether to capture content."""
        ...


class Tracer(Protocol):
    """Open spans using the supplied name verbatim, without a vendor dependency."""

    def span(self, name: str, **attributes: object) -> AbstractContextManager[Span]:
        """Open and close a span named verbatim, starting with the supplied attributes."""
        ...


@dataclass(frozen=True, slots=True)
class TraceSession:
    session_id: str


def current() -> Tracer:
    return _current.get()


def traced[F: Callable[..., Any]](fn: F) -> F:
    if not (inspect.isfunction(fn) or inspect.ismethod(fn)):
        raise DeclarationError("traced expects a Python function or method")
    if inspect.isgeneratorfunction(fn) or inspect.isasyncgenfunction(fn):
        raise DeclarationError("Use span() inside generator functions to trace iteration")
    name = f"{fn.__module__}.{fn.__qualname__}"
    location: dict[str, str | int] = {"code.function.name": name}
    source = inspect.unwrap(fn)
    if inspect.isfunction(source) or inspect.ismethod(source):
        location["code.file.path"] = source.__code__.co_filename
        location["code.line.number"] = source.__code__.co_firstlineno
    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def run_async(*args: object, **kwargs: object) -> object:
            tracer = current()
            if tracer is _NOOP:
                return await fn(*args, **kwargs)
            with span(name, scope=None, **location):
                return await fn(*args, **kwargs)

        return cast(F, run_async)

    @functools.wraps(fn)
    def run(*args: object, **kwargs: object) -> object:
        tracer = current()
        if tracer is _NOOP:
            return fn(*args, **kwargs)
        with span(name, scope=None, **location):
            return fn(*args, **kwargs)

    return cast(F, run)


def record(**attributes: str | bool | int | float) -> None:
    active = _active_span.get()
    if active is not None:
        for key, value in attributes.items():
            active.set_attribute(key, value)


@contextmanager
def span(
    name: str, *, scope: Scope | PluginScope | None = None, **attributes: object
) -> Generator[Span]:
    tracer = _select(scope) if scope is not None else current()
    session_id = _session(scope) if scope is not None else _session_id.get()
    if session_id is not None:
        attributes.setdefault("session_id", session_id)
    with _using(tracer, session_id), tracer.span(name, **attributes) as active:
        token = _active_span.set(active)
        try:
            yield active
        finally:
            _active_span.reset(token)


@contextmanager
def bind_tracer(scope: Scope | PluginScope) -> Generator[None]:
    with _using(_select(scope), _session(scope)):
        yield


class HookTracing:
    def __init__(self, *, trace_hooks: bool = False) -> None:
        self.trace_hooks = trace_hooks

    @contextmanager
    def invoke(self, scope: Scope, invocation: HookInvocation) -> Generator[None]:
        with bind_tracer(scope):
            if not self.trace_hooks:
                yield
                return
            callback = invocation.callback
            name = getattr(callback, "__qualname__", type(callback).__qualname__)
            module = getattr(callback, "__module__", type(callback).__module__)
            event = invocation.event
            registered = invocation.registered_event
            registered_name = f"{registered.__module__}.{registered.__qualname__}"
            with span(
                "harnessed.hook",
                **{
                    "harnessed.hook.event": f"{event.__module__}.{event.__qualname__}",
                    "harnessed.hook.registered_event": registered_name,
                    "code.function.name": f"{module}.{name}",
                    "harnessed.hook.owner": invocation.owner_name,
                    "harnessed.hook.priority": invocation.priority,
                },
            ):
                yield


class _NoopSpan(Span):
    def set_attribute(self, name: str, value: object) -> None:
        pass


class _NoopTracer(Tracer):
    @override
    def span(self, name: str, **attributes: object) -> AbstractContextManager[Span]:
        return nullcontext(_NoopSpan())


def _select(scope: Scope | PluginScope) -> Tracer:
    return scope.get(Tracer, _NOOP)


def _session(scope: Scope | PluginScope) -> str | None:
    session = scope.get(TraceSession)
    return session.session_id if session is not None else None


@contextmanager
def _using(tracer: Tracer, session_id: str | None) -> Generator[None]:
    active = (
        _active_span.set(None)
        if tracer is not current() or session_id != _session_id.get()
        else None
    )
    token = _current.set(tracer)
    correlation = _session_id.set(session_id)
    try:
        yield
    finally:
        _session_id.reset(correlation)
        _current.reset(token)
        if active is not None:
            _active_span.reset(active)


_NOOP = _NoopTracer()
_current: ContextVar[Tracer] = ContextVar("harnessed_tracer", default=_NOOP)
_session_id: ContextVar[str | None] = ContextVar("harnessed_trace_session", default=None)
_active_span: ContextVar[Span | None] = ContextVar("harnessed_active_span", default=None)

__all__ = ["Span", "Tracer", "current", "record", "span", "traced"]
