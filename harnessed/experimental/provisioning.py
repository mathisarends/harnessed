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
from harnessed.plugin import Installable, InstallableRegistry, Plugin, PluginConfig
from harnessed.shell import SANDBOX_SHELL
from harnessed.tools import ToolError, tool


class InstallMode(StrEnum):
    """Choose whether activation may install packages without a model tool call."""

    ON_DEMAND = "on_demand"
    ON_MOUNT = "on_mount"


@dataclass(frozen=True, config=VALUE_CONFIG)
class InstallableInfo:
    """The complete model-facing identity of one package requirement."""

    manager: NonEmptyText
    name: NonEmptyText
    version: NonEmptyText | None

    def __str__(self) -> str:
        package = f"{self.manager}:{self.name}"
        return package if self.version is None else f"{package}=={self.version}"


class _Entry(NamedTuple):
    info: InstallableInfo
    recipe: Installable


class _Config(PluginConfig):
    mode: InstallMode
    allow: tuple[InstanceOf[Installable], ...] | None
    timeout_seconds: float = Field(gt=0, le=600)


class _Action(StrEnum):
    ENSURE = "ensure"


class Installables(Plugin[_Config], slot="installables", provides=True):
    """Manage sandbox packages for active plugins. Automatic installation is opt-in."""

    _shell = needs(SANDBOX_SHELL)
    _declarations = PluginState[dict[RegistrationState, tuple[_Entry, ...]]](dict)
    _lock = PluginState(asyncio.Lock)

    def __init__(
        self,
        *,
        mode: InstallMode = InstallMode.ON_DEMAND,
        allow: Sequence[Installable] | None = None,
        timeout_seconds: float = 120.0,
    ) -> None:
        allowed = None if allow is None else tuple(allow)
        super().__init__(config=_Config(mode=mode, allow=allowed, timeout_seconds=timeout_seconds))

    @override
    async def setup(self, scope: PluginScope) -> None:
        scope.provide(InstallableRegistry, self)

    @override
    def instructions(self) -> str:
        if self.config.mode is InstallMode.ON_MOUNT:
            policy = "The sandbox prepares declared packages automatically at plugin activation."
        else:
            policy = (
                "Before using a required package, call list_installables, then ensure_installable "
                "with the listed manager, name and version."
            )
        return (
            f"{policy} To declare sandbox packages, override the synchronous installables() "
            "method on your plugin. Return a list of UvTool, NpmTool or AptPackage values from "
            "harnessed.experimental, each with a package name and optional exact version."
        )

    def review_execution(self, action: StrEnum | None) -> ShellExecution | None:
        if action is _Action.ENSURE and isinstance(self._shell, ShellExecutionProvider):
            return self._shell.shell_execution(Path())
        return None

    async def register(self, items: Sequence[Installable], *, owner: PluginScope) -> None:
        """Validate the entire batch before running commands or publishing declarations."""
        if self.config.mode is InstallMode.ON_MOUNT:
            async with self._lock:
                entries = self._prepare(items)
                active = self._available()
                for entry in entries:
                    if entry.info not in active:
                        await self._ensure(entry)
        else:
            # A declaration alone must not wait for a running installation.
            entries = self._prepare(items)

        declarations = self._declarations

        def install(state: RegistrationState) -> Callable[[], object]:
            declarations[state] = entries
            return lambda: declarations.pop(state)

        owner.register(install)

    @tool(readonly=True)
    async def list_installables(self) -> tuple[InstallableInfo, ...]:
        """List allowed requirements from active plugins without running commands."""
        return tuple(self._available())

    @tool(action=_Action.ENSURE, timeout_seconds=600)
    async def ensure_installable(
        self,
        name: NonEmptyText,
        version: NonEmptyText | None = None,
        *,
        manager: NonEmptyText = "uv",
    ) -> str:
        """Ensure one listed sandbox package. Copy its manager, name and version exactly."""
        requested = InstallableInfo(manager, name, version)
        async with self._lock:
            # A waiting call must not follow a replacement to a different requirement.
            entry = self._available().get(requested)
            if entry is None:
                raise ToolError(f"{requested} is not available. Check list_installables.")
            await self._ensure(entry)
            return f"{requested} is installed in the sandbox."

    def _prepare(self, items: Sequence[Installable]) -> tuple[_Entry, ...]:
        existing = chain.from_iterable(self._declarations.values())
        claimed = {(entry.info.manager, entry.info.name): entry for entry in existing}
        selected: dict[InstallableInfo, _Entry] = {}
        for item in items:
            info = _identity(item)
            recipe = self._allowed(item, info)
            if recipe is None:
                if self.config.mode is InstallMode.ON_MOUNT:
                    raise ToolError(f"Installation of {info} is not allowed")
                continue
            entry = _Entry(info, recipe)
            previous = claimed.setdefault((info.manager, info.name), entry)
            if previous != entry:
                raise PluginConflict(f"Conflicting installables: {previous.info} and {info}")
            selected[info] = entry
        return tuple(selected.values())

    def _allowed(self, item: Installable, info: InstallableInfo) -> Installable | None:
        if self.config.allow is None:
            return item
        # Run the application's recipe, even if a contributor supplies a lookalike.
        for allowed in self.config.allow:
            if type(allowed) is type(item) and _identity(allowed) == info:
                return allowed
        return None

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


def _identity(item: Installable) -> InstallableInfo:
    if not isinstance(item, Installable):
        raise TypeError("installables() must return Installable recipes")
    return InstallableInfo(item.manager, item.name, item.version)
