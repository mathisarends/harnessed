from collections.abc import AsyncGenerator, Iterable, Iterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from itertools import chain
from typing import Any

from harnessed.approvals.responders import PARENT_APPROVER
from harnessed.children import ChildSessionRequest
from harnessed.context.tool_output_limit import ToolOutputLimit
from harnessed.events.registry import EventRegistry
from harnessed.kernel import Scope
from harnessed.output import OutputContract
from harnessed.output.contracts import OutputTypes
from harnessed.plugin import Plugin, plugin_events
from harnessed.prompts.instructions import PromptRenderer
from harnessed.prompts.values import PromptComposition
from harnessed.sessions import SessionRecovery, SessionState, SessionStore
from harnessed.skills import SkillCatalog, SkillRegistry, skill_prompt

from .composition import PluginValidation, compose_plugins
from .opener import open_session
from .services import RuntimeServices
from .session import Session

# A covariant sequence lets lists of concrete plugin types be nested.
type PluginEntry = Plugin | Sequence[PluginEntry]


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionOpening:
    state: SessionState | SessionRecovery | None = None
    id: str | None = None
    store: SessionStore | None = None
    commit_timeout_seconds: float | None = None
    restore_outputs: Iterable[type[Any] | OutputContract[Any]] = ()
    child: ChildSessionRequest | None = None


class AgentDefinition:
    """The plugins an agent resolved to, shared by every session it opens.

    Nested lists and tuples are flattened in the supplied order. The list holds
    one ``PromptRenderer``; the plugins' instructions and skills follow its
    document. Each opened session mounts its own activations.
    """

    def __init__(
        self,
        plugins: Iterable[PluginEntry],
        *,
        plugin_validation: PluginValidation = PluginValidation.ERROR,
    ) -> None:
        self.plugin_validation = PluginValidation(plugin_validation)
        self.plugins = tuple(_flatten(plugins))
        self._fixed = (RuntimeServices(),)
        self.description = compose_plugins(self.plugins, fixed=self._fixed)
        contributions = [plugin.prompt_contribution() for plugin in self.plugins]
        self._skills = tuple(
            contribution
            for plugin in self.plugins
            if (contribution := plugin.skill_contribution()) is not None
        )
        if self._skills:
            contributions.append(skill_prompt(self._skills))
        renderer = next(plugin for plugin in self.plugins if isinstance(plugin, PromptRenderer))
        self.prompt = PromptComposition(renderer.document, contributions)
        self._events = EventRegistry(chain.from_iterable(map(plugin_events, self.plugins)))

    @asynccontextmanager
    async def session(self, opening: SessionOpening) -> AsyncGenerator[Session]:
        """Mount the plugins in a scope of their own and close it with the session."""
        async with Scope() as scope:
            yield await self._open(scope, opening)

    async def _open(self, scope: Scope, opening: SessionOpening) -> Session:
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


def _flatten(plugins: Iterable[PluginEntry]) -> Iterator[Plugin]:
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
            case _:
                raise TypeError("Expected a Plugin instance")
