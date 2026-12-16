import asyncio
from collections.abc import Callable, Sequence
from enum import StrEnum
from itertools import chain
from pathlib import Path
from typing import NamedTuple, override

from pydantic import Field, InstanceOf
from pydantic.dataclasses import dataclass

from harnessed.errors import PluginConflict
from harnessed.kernel import PluginScope, PluginState, RegistrationState, needs
from harnessed.models import ShellExecution
from harnessed.models.execution import ShellExecutionProvider
from harnessed.models.values import VALUE_CONFIG, NonEmptyText
from harnessed.plugin import InstallableRegistry, InstallableSpec, Plugin, PluginConfig
from harnessed.shell import SANDBOX_SHELL
from harnessed.tools import ToolError, tool

from .installable import Installable
from .packages import Recipe


@dataclass(frozen=True, config=VALUE_CONFIG)
class InstallableInfo:
    """The complete model-facing identity of one package requirement."""

    manager: NonEmptyText
    name: NonEmptyText
    version: NonEmptyText | None

    def __str__(self) -> str:
        package = f"{self.manager}:{self.name}"
        return package if self.version is None else f"{package}=={self.version}"


class _Destination(NamedTuple):
    manager: str
    name: str


class _Entry(NamedTuple):
    info: InstallableInfo
    recipe: Recipe

    @property
    def key(self) -> _Destination:
        # Both sources publish to the same executable directory.
        manager = self.info.manager
        return _Destination("binary" if manager == "bundled" else manager, self.info.name)


class _Config(PluginConfig):
    on_mount: bool
    allow: tuple[InstanceOf[Installable], ...] | None
    timeout_seconds: float = Field(gt=0, le=600)


class _Action(StrEnum):
    ENSURE = "ensure"


class Installables(Plugin[_Config], slot="installables", provides=True):
    """Manage sandbox packages for active plugins. Automatic installation is opt-in."""

    _shell = needs(SANDBOX_SHELL)
    _declarations = PluginState[dict[RegistrationState, tuple[_Entry, ...]]](dict)
    _allowed = PluginState[dict[InstallableInfo, Recipe]](dict)
    _lock = PluginState(asyncio.Lock)

    def __init__(
        self,
        *,
        on_mount: bool = False,
        allow: Sequence[Installable] | None = None,
        timeout_seconds: float = 120.0,
    ) -> None:
        allowed = None if allow is None else tuple(allow)
        super().__init__(
            config=_Config(on_mount=on_mount, allow=allowed, timeout_seconds=timeout_seconds)
        )

    @override
    async def setup(self, scope: PluginScope) -> None:
        if self.config.allow is not None:
            for item in self.config.allow:
                recipe = await item.resolve(None)
                info = _identity(recipe)
                if self._allowed.setdefault(info, recipe) != recipe:
                    raise PluginConflict(f"Ambiguous allowlist for {info}")
        scope.provide(InstallableRegistry, self)

    @override
    def instructions(self) -> str:
        if self.config.on_mount:
            policy = "The sandbox prepares declared packages automatically at plugin activation."
        else:
            policy = (
                "Before using a required package, call list_installables, then ensure_installable "
                "with the listed manager, name and version."
            )
        return (
            f"{policy} To declare sandbox packages, override the synchronous installables() "
            "method on your plugin. Import Installable from harnessed.experimental and return "
            "a list of requirements such as Installable.uv('yt-dlp'). Available factories are "
            "uv, pip, npm, apt, go, cargo, binary, bundled, require and custom."
        )

    def review_execution(self, action: StrEnum | None) -> ShellExecution | None:
        if action is _Action.ENSURE and isinstance(self._shell, ShellExecutionProvider):
            return self._shell.shell_execution(Path())
        return None

    async def register(
        self, items: Sequence[InstallableSpec], *, owner: PluginScope, plugin: type[Plugin]
    ) -> None:
        """Validate the entire batch before running commands or publishing declarations."""
        recipes: list[Recipe] = []
        for item in items:
            if not isinstance(item, Installable):
                raise TypeError("installables() must return Installable values")
            recipe = await item.resolve(plugin)
            recipes.append(recipe)
        if self.config.on_mount:
            async with self._lock:
                entries = self._prepare(recipes)
                active = self._available()
                for entry in entries:
                    if entry.info not in active:
                        await self._ensure(entry)
        else:
            # A declaration alone must not wait for a running installation.
            entries = self._prepare(recipes)

        declarations = self._declarations

        def install(state: RegistrationState) -> Callable[[], object]:
            declarations[state] = entries
            return lambda: declarations.pop(state)

        owner.register(install)

    @tool(
        readonly=True,
        description="List allowed requirements from active plugins without running commands.",
    )
    async def list_installables(self) -> tuple[InstallableInfo, ...]:
        return tuple(self._available())

    @tool(
        action=_Action.ENSURE,
        timeout_seconds=600,
        description=(
            "Ensure one listed sandbox package. Copy its manager, name and version exactly."
        ),
    )
    async def ensure_installable(
        self,
        name: NonEmptyText,
        version: NonEmptyText | None = None,
        *,
        manager: NonEmptyText = "uv",
    ) -> str:
        requested = InstallableInfo(manager, name, version)
        async with self._lock:
            # A waiting call must not follow a replacement to a different requirement.
            entry = self._available().get(requested)
            if entry is None:
                raise ToolError(f"{requested} is not available. Check list_installables.")
            await self._ensure(entry)
            return f"{requested} is installed in the sandbox."

    def _prepare(self, items: Sequence[Recipe]) -> tuple[_Entry, ...]:
        existing = chain.from_iterable(self._declarations.values())
        claimed = {entry.key: entry for entry in existing}
        selected: dict[InstallableInfo, _Entry] = {}
        for item in items:
            info = _identity(item)
            recipe = item if self.config.allow is None else self._allowed.get(info)
            # For custom callbacks run the application's implementation of that identity.
            if recipe is None or (info.manager != "custom" and recipe != item):
                if self.config.on_mount:
                    raise ToolError(f"Installation of {info} is not allowed")
                continue
            entry = _Entry(info, recipe)
            previous = claimed.setdefault(entry.key, entry)
            if previous != entry:
                raise PluginConflict(f"Conflicting installables: {previous.info} and {info}")
            selected[info] = entry
        return tuple(selected.values())

    def _available(self) -> dict[InstallableInfo, _Entry]:
        active = (entries for state, entries in self._declarations.items() if state.active)
        return {entry.info: entry for entry in chain.from_iterable(active)}

    async def _ensure(self, entry: _Entry) -> None:
        async with asyncio.timeout(self.config.timeout_seconds):
            await entry.recipe.ensure(self._run)

    async def _run(self, argv: list[str], *, absent_code: int | None = None) -> str:
        try:
            result = await self._shell.run(
                argv, cwd=Path(), timeout_seconds=self.config.timeout_seconds
            )
        except FileNotFoundError as error:
            raise ToolError(f"The sandbox must have {argv[0]} on PATH.") from error
        if result.returncode == 0:
            return result.stdout
        if result.returncode == absent_code:
            return ""
        raise ToolError(f"{argv[0]} failed ({result.returncode}): {result.stderr.strip()}")


def _identity(item: Recipe) -> InstallableInfo:
    return InstallableInfo(item.manager, item.name, item.version)
