import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
from types import TracebackType
from typing import Protocol, Self

from harnessed.errors import HostClosed, PluginDependencyError
from harnessed.kernel import Scope, ServiceKey
from harnessed.plugin import Plugin, Service

from .composition import CompositionDescription, PluginValidation, compose_plugins, validate_plugins
from .harness import Harness, SessionRunner, flatten_plugins

type _HostPlugin = Plugin | Sequence[_HostPlugin]


class AgentBinder(Protocol):
    """The host service through which plugins bind reusable agent definitions."""

    def bind(self, agent: Harness) -> SessionRunner:
        """Bind an Agent or Harness without mounting plugins or changing the definition."""
        ...


class Host:
    """Own shared plugins and all sessions opened through this host's bindings."""

    def __init__(
        self,
        *plugins: _HostPlugin,
        plugin_validation: PluginValidation = PluginValidation.ERROR,
    ) -> None:
        self._plugins = tuple(flatten_plugins(plugins))
        self._validation = PluginValidation(plugin_validation)
        self._scope: Scope | None = None
        self._ready = False
        self._sessions: dict[_HostedSession, None] = {}
        binder = Service(AgentBinder, self)
        self._description = compose_plugins(self._plugins, fixed=(binder,))

    async def __aenter__(self) -> Self:
        if self._scope is not None:
            raise RuntimeError("Host is already entered")
        scope = Scope()
        self._scope = scope
        try:
            scope.provide(AgentBinder, self)
            await scope.install(self._plugins, settle=True)
            validate_plugins(scope, self._validation)
        except BaseException:
            # Failed or cancelled startup still owns every resource acquired so far.
            try:
                cleanup = asyncio.create_task(scope.aclose())
                await _finish_cleanup(cleanup)
            finally:
                self._scope = None
            raise
        self._ready = True
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        scope = self._running_scope()
        self._ready = False
        stack = AsyncExitStack()
        stack.push_async_callback(scope.aclose)
        for session in self._sessions:
            stack.push_async_callback(session.close)
        try:
            cleanup = asyncio.create_task(stack.aclose())
            await _finish_cleanup(cleanup)
        finally:
            self._sessions.clear()
            self._scope = None

    def __getitem__[T](self, key: ServiceKey[T]) -> T:
        return self._running_scope()[key]

    def get[T](self, key: ServiceKey[T]) -> T | None:
        return self._running_scope().get(key)

    def bind(self, agent: Harness) -> SessionRunner:
        """Create a runner that can open sessions while this host is entered."""
        inherited = (*self._description.fixed, *self._description.plugins)
        description = replace(agent.describe(), host=inherited)
        return SessionRunner(agent.prepare_session, self._session, description)

    def describe(self) -> CompositionDescription:
        """Inspect the host plugin declarations before mounting them."""
        return self._description

    def _running_scope(self) -> Scope:
        if self._scope is None or not self._ready:
            raise HostClosed("Enter the Host with 'async with' before opening a session or service")
        return self._scope

    @asynccontextmanager
    async def _session[T](
        self, prepare: Callable[[Scope], Awaitable[T]]
    ) -> AsyncGenerator[T, None]:
        scope = self._running_scope().fork()
        session = _HostedSession(scope, prepare)
        self._sessions[session] = None
        try:
            try:
                # Only close() cancels startup, so a second caller cannot interrupt rollback.
                opened = await asyncio.shield(session.opening)
            except PluginDependencyError as exc:
                exc.add_note("Required services were looked up in the session and its host.")
                raise
            self._running_scope()
            yield opened
        finally:
            try:
                await session.close()
            finally:
                self._sessions.pop(session, None)


class _HostedSession[T]:
    def __init__(self, scope: Scope, prepare: Callable[[Scope], Awaitable[T]]) -> None:
        self._scope = scope
        self.opening = asyncio.ensure_future(prepare(scope))
        self._closing: asyncio.Task[None] | None = None

    async def close(self) -> None:
        # The host and the session context may start closing at the same time.
        if self._closing is None:
            self._closing = asyncio.create_task(self._close())
        await _finish_cleanup(self._closing)

    async def _close(self) -> None:
        self.opening.cancel()
        await asyncio.gather(self.opening, return_exceptions=True)
        await self._scope.aclose()


async def _finish_cleanup(task: asyncio.Task[None]) -> None:
    """Propagate caller cancellation after resources and their dependents finish closing."""
    cancellation = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            cancellation = exc
    task.result()
    if cancellation is not None:
        raise cancellation
