from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable, Iterator, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from functools import partial
from itertools import chain
from typing import Any, Protocol, Unpack, overload

from harnessed.approvals.responders import PARENT_APPROVER
from harnessed.children import ChildSessionRequest
from harnessed.context.tool_output_limit import ToolOutputLimit
from harnessed.errors import ConfigError
from harnessed.events.registry import EventRegistry
from harnessed.kernel import Scope
from harnessed.models import Model, UserMessage
from harnessed.output import OutputContract
from harnessed.output.contracts import OutputTypes
from harnessed.output.result import RunResult
from harnessed.plugin import Plugin, Service, plugin_events
from harnessed.prompts import SystemPrompt
from harnessed.prompts.instructions import PromptRenderer
from harnessed.prompts.values import PromptComposition
from harnessed.sessions import SessionRecovery, SessionState, SessionStore
from harnessed.skills import SkillCatalog, SkillRegistry, skill_prompt
from harnessed.skills.tools import SkillTools

from .composition import CompositionDescription, PluginValidation, compose_plugins
from .loop import Loop
from .opener import open_session
from .options import RunOptions
from .services import RuntimeServices
from .session import Session

# A covariant sequence lets lists of concrete plugin types be nested.
type _PluginEntry = Plugin | Model | SystemPrompt | Sequence[_PluginEntry]


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionOpening:
    state: SessionState | SessionRecovery | None = None
    id: str | None = None
    store: SessionStore | None = None
    commit_timeout_seconds: float | None = None
    restore_outputs: Iterable[type[Any] | OutputContract[Any]] = ()
    child: ChildSessionRequest | None = None


class SessionOwner(Protocol):
    def __call__[T](
        self, prepare: Callable[[Scope], Awaitable[T]], /
    ) -> AbstractAsyncContextManager[T]:
        """Own startup and cleanup of a fresh scope around the prepared session."""
        ...


class SessionRunner:
    """Open sessions and run turns with a configured composition and resource lifetime."""

    def __init__(
        self,
        prepare_session: Callable[[SessionOpening, Scope], Awaitable[Session]],
        owner: SessionOwner,
        description: CompositionDescription,
    ) -> None:
        self._prepare_session = prepare_session
        self._owner = owner
        self._description = description

    def describe(self) -> CompositionDescription:
        """Inspect the configured plugins and their service declarations without mounting."""
        return self._description

    @asynccontextmanager
    async def session(
        self,
        *,
        state: SessionState | SessionRecovery | None = None,
        id: str | None = None,
        store: SessionStore | None = None,
        commit_timeout_seconds: float | None = None,
        restore_outputs: Iterable[type[Any] | OutputContract[Any]] = (),
    ) -> AsyncGenerator[Session]:
        """Open a live conversation, optionally continuing an application-owned value.

        With a ``store``, the session persists itself: opening with an ``id``
        reopens what the store holds for it, or starts the session fresh, and
        every ``SessionCommit`` of this session and of its child sessions is
        written at durability barriers. Harnessed does not store conversations
        itself. A store's ``write`` must not write to or flush its own session.
        ``commit_timeout_seconds`` bounds each write; an expired one fails the
        commit with ``CommitTimeout``. Child sessions share the deadline.

        ``state`` continues an in-memory value instead: a terminal
        ``SessionState``, or a ``SessionRecovery`` whose journal may contain an
        open turn. Interrupted activity is repaired on open. With a store, only
        a ``SessionState`` for a session the store does not hold is accepted.
        """
        opening = SessionOpening(
            state=state,
            id=id,
            store=store,
            commit_timeout_seconds=commit_timeout_seconds,
            restore_outputs=restore_outputs,
        )
        async with self._owner(partial(self._prepare_session, opening)) as session:
            yield session

    @asynccontextmanager
    async def child_session(self, request: ChildSessionRequest) -> AsyncGenerator[Session]:
        """Open the isolated child conversation for its initial run or a follow-up."""
        opening = SessionOpening(
            id=request.session_id,
            state=request.state,
            store=request.store,
            commit_timeout_seconds=request.commit_timeout_seconds,
            child=request,
        )
        async with self._owner(partial(self._prepare_session, opening)) as session:
            yield session

    @overload
    async def run[T](
        self,
        content: str | UserMessage,
        *,
        state: SessionState | None = None,
        output: type[T] | OutputContract[T],
        **options: Unpack[RunOptions],
    ) -> RunResult[T]: ...

    @overload
    async def run(
        self,
        content: str | UserMessage,
        *,
        state: SessionState | None = None,
        output: None = None,
        **options: Unpack[RunOptions],
    ) -> RunResult[None]: ...

    async def run(
        self,
        content: str | UserMessage,
        *,
        state: SessionState | None = None,
        output: type[Any] | OutputContract[Any] | None = None,
        **options: Unpack[RunOptions],
    ) -> RunResult[Any]:
        """Run one task in a new session."""
        async with self.session(state=state) as session:
            return await session.run(content, output=output, **options)


class Harness(SessionRunner):
    """Open sessions from an explicit plugin list; nothing else is mounted.

    The model, the system prompt, the loop, approvals and the context policy
    fill the ``model``, ``prompt``, ``loop``, ``approvals`` and ``context``
    slots. Only a loop is required. Without approvals every tool runs. Without
    a context strategy requests are sent as they are, nothing is compacted and
    only the default tool output limit applies.
    ``Agent`` builds this list from keyword arguments.

    A ``Model`` and a ``SystemPrompt`` are values shared by every session rather
    than plugins rebuilt per session. List them as they are: the harness
    publishes the model as ``Service(Model, model)`` and mounts the prompt
    renderer where the ``SystemPrompt`` stands. Without one the renderer mounts
    first and renders the plugins' instructions alone.

    ``TokenEstimates()`` provides the token counter that ``Context`` and other
    plugins need, and ``SkillTools()`` the tools that load the skills plugins
    bring. Plugins that bring skills require it.

    Nested lists and tuples are flattened in the supplied order. The session
    log, tool registry and system prompt store are the fixed vocabulary plugins
    build on. Each opened session owns its runtime and plugin lifetimes, and the
    caller receives and owns the conversation state.
    """

    def __init__(
        self,
        *plugins: _PluginEntry,
        plugin_validation: PluginValidation = PluginValidation.ERROR,
    ) -> None:
        self.plugin_validation = PluginValidation(plugin_validation)
        listed = tuple(flatten_plugins(plugins))
        renderer = next((plugin for plugin in listed if isinstance(plugin, PromptRenderer)), None)
        if renderer is None:
            # Plugin instructions are rendered even when the application lists no text.
            renderer = PromptRenderer()
            listed = (renderer, *listed)
        self.plugins = listed
        self._fixed = (RuntimeServices(),)
        description = compose_plugins(self.plugins, fixed=self._fixed)
        if not any(isinstance(plugin, Loop) for plugin in self.plugins):
            raise ConfigError("No Loop fills the 'loop' slot; add ReActLoop() or use Agent(...)")
        contributions = [plugin.prompt_contribution() for plugin in self.plugins]
        self._skills = tuple(
            contribution
            for plugin in self.plugins
            if (contribution := plugin.skill_contribution()) is not None
        )
        if self._skills:
            contributions.append(skill_prompt(self._skills))
        self.prompt = PromptComposition(renderer.document, contributions)
        self._events = EventRegistry(chain.from_iterable(map(plugin_events, self.plugins)))

        super().__init__(self.prepare_session, _standalone_session, description)

    async def prepare_session(self, opening: SessionOpening, scope: Scope) -> Session:
        """Mount this definition in an owned session scope."""
        if opening.child is not None:
            scope.provide(ChildSessionRequest, opening.child)
            scope.provide(PARENT_APPROVER, opening.child.approver)
        scope.provide(EventRegistry, self._events.copy())
        # Validators are per session, so dynamic output types never leak between them.
        outputs = OutputTypes()
        for output in opening.restore_outputs:
            outputs.register(output)
        scope.provide(OutputTypes, outputs)
        # A context policy in the list publishes its own limit over this default.
        scope.provide(ToolOutputLimit, ToolOutputLimit())
        scope.provide(PromptComposition, self.prompt)
        skills = SkillRegistry(configured=self._skills)
        if self._skills and not any(isinstance(plugin, SkillTools) for plugin in self.plugins):
            await skills.validate_without_tools()
        scope.provide(SkillRegistry, skills)
        scope.provide(SkillCatalog, skills)
        await scope.install(self._fixed, settle=True)
        pending = await scope.install_available(self.plugins)
        return await open_session(
            scope,
            opening.state,
            pending=pending,
            plugin_validation=self.plugin_validation,
            store=opening.store,
            commit_timeout_seconds=opening.commit_timeout_seconds,
            id=opening.id,
        )


@asynccontextmanager
async def _standalone_session[T](
    prepare: Callable[[Scope], Awaitable[T]],
) -> AsyncGenerator[T, None]:
    async with Scope() as scope:
        yield await prepare(scope)


def flatten_plugins(plugins: Iterable[_PluginEntry]) -> Iterator[Plugin]:
    stack = [(plugins, iter(plugins))]
    active_groups = {id(plugins)}
    while stack:
        group, entries = stack[-1]
        try:
            entry = next(entries)
        except StopIteration:
            stack.pop()
            active_groups.remove(id(group))
            continue
        match entry:
            case Plugin():
                yield entry
            case list() | tuple():
                group_id = id(entry)
                if group_id in active_groups:
                    raise TypeError("Plugin groups cannot contain themselves")
                stack.append((entry, iter(entry)))
                active_groups.add(group_id)
            case Model():
                yield Service(Model, entry)
            case SystemPrompt():
                yield PromptRenderer(entry)
            case _:
                raise TypeError("Expected a Plugin instance, a Model or a SystemPrompt")
