from collections.abc import AsyncGenerator, Iterable, Iterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from itertools import chain
from typing import Any

from harnessed.approvals.responders import PARENT_APPROVER
from harnessed.children import ChildSessionRequest
from harnessed.context import ToolOutputLimit
from harnessed.errors import DeclarationError
from harnessed.events.registry import EventRegistry
from harnessed.kernel import Scope
from harnessed.output.contracts import OutputTypes
from harnessed.plugin import Plugin
from harnessed.prompts.instructions import PromptRenderer
from harnessed.prompts.values import PromptComposition, PromptContribution
from harnessed.sessions import SessionState, SessionStore
from harnessed.skills import SkillCatalog, SkillContribution, SkillRegistry, skill_prompt

from .composition import PluginValidation, compose_plugins
from .opener import open_session
from .services import RuntimeServices
from .session import Session
from .workspaces import workspace_specs

type PluginEntry = Plugin | Sequence[PluginEntry]


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionOpening:
    state: SessionState | None = None
    id: str | None = None
    store: SessionStore | None = None
    commit_timeout_seconds: float | None = None
    restore_outputs: Iterable[type[Any]] = ()
    child: ChildSessionRequest | None = None


class AgentDefinition:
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
        self._skills = _skill_contributions(self.plugins)
        self.prompt = _prompt_composition(self.plugins, contributions, self._skills)
        self._events = EventRegistry(
            chain.from_iterable(type(plugin).emits for plugin in self.plugins)
        )

    @asynccontextmanager
    async def session(self, opening: SessionOpening) -> AsyncGenerator[Session]:
        async with Scope() as scope:
            yield await self._open(scope, opening)

    async def _open(self, scope: Scope, opening: SessionOpening) -> Session:
        if opening.child is not None:
            scope.provide(ChildSessionRequest, opening.child)
            scope.provide(PARENT_APPROVER, opening.child.approver)
        scope.provide(EventRegistry, self._events.copy())
        outputs = OutputTypes()
        for output in opening.restore_outputs:
            outputs.register(output)
        scope.provide(OutputTypes, outputs)
        scope.provide(ToolOutputLimit, ToolOutputLimit())
        scope.provide(PromptComposition, self.prompt)
        skills = SkillRegistry(configured=self._skills)
        scope.provide(SkillRegistry, skills)
        scope.provide(SkillCatalog, skills)
        await scope.install(self._fixed, settle=True)
        pending = await scope.install_available(workspace_specs(self.plugins, scope))
        return await open_session(
            scope,
            opening.state,
            pending=pending,
            plugin_validation=self.plugin_validation,
            store=opening.store,
            commit_timeout_seconds=opening.commit_timeout_seconds,
            id=opening.id,
        )


def _skill_contributions(plugins: tuple[Plugin, ...]) -> tuple[SkillContribution, ...]:
    return tuple(
        contribution
        for plugin in plugins
        if (contribution := plugin.skill_contribution()) is not None
    )


def _prompt_composition(
    plugins: tuple[Plugin, ...],
    contributions: list[PromptContribution],
    skills: tuple[SkillContribution, ...],
) -> PromptComposition:
    if skills:
        contributions.append(skill_prompt(skills))
    renderer = next(plugin for plugin in plugins if isinstance(plugin, PromptRenderer))
    return PromptComposition(renderer.document, contributions)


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
                    raise DeclarationError("Plugin groups cannot contain themselves")
                stack.append((entry, iter(entry)))
                active_groups.add(group_id)
            case _:
                raise DeclarationError("Expected a Plugin instance")
