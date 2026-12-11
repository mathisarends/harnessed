from collections.abc import Callable, Iterable
from dataclasses import dataclass
from itertools import chain
from typing import Protocol
from xml.sax.saxutils import escape, quoteattr

from harnessed.errors import ConfigError
from harnessed.kernel import Key, PluginScope, RegistrationState, Scope
from harnessed.prompts import Instructions, SystemPrompt, SystemPromptStore
from harnessed.prompts.values import PromptComposition, PromptContribution

from .contribution import SkillContribution, check_unique
from .values import SkillEntry

# The plugin in the ``skill_tools`` slot publishes itself here, so the registry can
# tell whether the model is able to load the skills a later mount advertises.
SKILL_TOOLS = Key[object]("SkillTools")


class SkillCatalog(Protocol):
    """The inspectable skills of the current session."""

    @property
    def entries(self) -> tuple[SkillEntry, ...]:
        """The skills of every active plugin, including source and shadow information."""
        ...


class SkillContributor(Protocol):
    """A plugin recipe whose skills join the sessions it is mounted in."""

    def skill_contribution(self) -> SkillContribution | None:
        """Collect the recipe's skill sources without reading them."""
        ...


@dataclass(frozen=True, slots=True, eq=False)
class _RecipeSkills:
    recipe: object
    entries: tuple[SkillEntry, ...]


@dataclass(frozen=True, slots=True, eq=False)
class _Registered:
    skills: _RecipeSkills
    registration: RegistrationState


class SkillRegistry:
    """Own a session's skills for the lifetime of the plugins contributing them.

    ``configured`` contributions are read once and join the agent's fixed system
    prompt. Skills of a plugin mounted later add a section of their own.
    """

    def __init__(self, *, configured: Iterable[SkillContribution] = ()) -> None:
        self._contributions = tuple(configured)
        self._configured: tuple[_RecipeSkills, ...] | None = None
        self._registered: list[_Registered] = []

    @property
    def entries(self) -> tuple[SkillEntry, ...]:
        return tuple(
            entry
            for registered in self._registered
            if registered.registration.active
            for entry in registered.skills.entries
        )

    async def activate(self, recipe: SkillContributor, *, owner: Scope) -> None:
        """Publish the recipe's skills until ``owner`` closes."""
        configured = await self._read_configured()
        skills = next((item for item in configured if item.recipe is recipe), None)
        if skills is None:
            contribution = recipe.skill_contribution()
            entries = () if contribution is None else await contribution.discover()
            await self.register_discovered(entries, owner=owner)
        elif skills.entries:
            owner.register(self._installation(skills))

    async def register_discovered(
        self, entries: tuple[SkillEntry, ...], *, owner: Scope | PluginScope
    ) -> None:
        """Publish a catalog discovered during activation as an owned prompt section."""
        if not entries:
            return
        if SKILL_TOOLS not in owner:
            _require_skill_tools(entries)
        await self._read_configured()
        owner.register(self._installation(_RecipeSkills(owner, entries)))
        text = await _section(entries, owner)
        owner[SystemPromptStore].section(text, owner=owner)

    async def validate_without_tools(self) -> None:
        """Require an empty catalog when opening a session without skill tools."""
        configured = await self._read_configured()
        _require_skill_tools(chain.from_iterable(item.entries for item in configured))

    async def render_configured(self) -> str:
        """Render the catalog of the configured plugins for the fixed system prompt."""
        configured = await self._read_configured()
        return _catalog(tuple(chain.from_iterable(item.entries for item in configured)))

    async def _read_configured(self) -> tuple[_RecipeSkills, ...]:
        if self._configured is None:
            configured: list[_RecipeSkills] = []
            for contribution in self._contributions:
                entries = await contribution.discover()
                configured.append(_RecipeSkills(contribution.recipe, entries))
            check_unique(chain.from_iterable(item.entries for item in configured))
            self._configured = tuple(configured)
        return self._configured

    def _installation(
        self, skills: _RecipeSkills
    ) -> Callable[[RegistrationState], Callable[[], object]]:
        def install(registration: RegistrationState) -> Callable[[], object]:
            # A configured plugin keeps its names while it waits for its dependencies.
            others = [item for item in self._configured or () if item is not skills]
            others.extend(registered.skills for registered in self._registered)
            distinct = dict.fromkeys(others)
            check_unique(chain(*(item.entries for item in distinct), skills.entries))
            registered = _Registered(skills, registration)
            self._registered.append(registered)
            return lambda: self._registered.remove(registered)

        return install


def skill_prompt(configured: Iterable[SkillContribution]) -> PromptContribution:
    """Contribute the configured plugins' catalog to an agent's system prompt."""
    sources = [str(contribution) for contribution in configured]
    section = Instructions.from_factory(
        factory=_render_configured,
        title="Skills",
        description=f"Skills: {'; '.join(sources)}; read at session startup",
    )
    return PromptContribution("skills", lambda: section)


def _require_skill_tools(entries: Iterable[SkillEntry]) -> None:
    plugins = dict.fromkeys(entry.plugin for entry in entries)
    if plugins:
        names = ", ".join(plugins)
        raise ConfigError(
            f"Skills from {names} require SkillTools(). List it in the harness or mount it "
            "before adding plugins with skills."
        )


async def _render_configured(scope: PluginScope) -> str:
    return await scope[SkillRegistry].render_configured()


async def _section(entries: tuple[SkillEntry, ...], scope: Scope | PluginScope) -> str:
    """Render a later mount's skills in the session's prompt format."""
    instructions = Instructions(title="Skills", text=_catalog(entries))
    document = SystemPrompt(instructions, format=scope[SystemPromptStore].format)
    composition = PromptComposition(document)
    return await composition.render()


def _catalog(entries: tuple[SkillEntry, ...]) -> str:
    if not entries:
        return ""
    items = [
        f"<skill name={quoteattr(entry.info.name)}>{escape(entry.info.description)}</skill>"
        for entry in entries
    ]
    return (
        "Skills provide task-specific instructions. Before starting a matching task, "
        "call load_skill with its name and follow the instructions.\n\n<skills>\n"
        + "\n".join(items)
        + "\n</skills>"
    )
