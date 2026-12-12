import asyncio
import inspect
from collections.abc import Callable, Sequence
from enum import StrEnum
from itertools import chain
from pathlib import Path
from typing import Annotated, override

from pydantic import ConfigDict, Field
from pydantic.dataclasses import dataclass

from harnessed.errors import PluginConflict
from harnessed.kernel import PluginScope, PluginState, RegistrationState, Scope, needs, registration
from harnessed.models import ShellExecution
from harnessed.models.execution import ShellExecutionProvider
from harnessed.runtime.plugin import Plugin, PluginConfig
from harnessed.tools import ToolError, tool
from harnessed.tools.workspace import SANDBOX_SHELL

type _Name = Annotated[str, Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=128)]
type _Version = Annotated[str, Field(pattern=r"^[0-9]+(\.[0-9]+)*$", max_length=64)]


@dataclass(frozen=True, config=ConfigDict(strict=True, extra="forbid"))
class UvTool:
    """A normalized Python distribution name and optional exact numeric release."""

    name: _Name
    version: _Version | None = None

    @property
    def requirement(self) -> str:
        return self.name if self.version is None else f"{self.name}=={self.version}"


class _Config(PluginConfig):
    allow: tuple[UvTool, ...] | None = None
    timeout_seconds: float = Field(gt=0, le=600)


class _Action(StrEnum):
    ENSURE = "ensure"


class Installables(Plugin[_Config], slot="installables", provides=True):
    """Offer explicit, on-demand installation of active plugins' CLIs inside a sandbox."""

    _shell = needs(SANDBOX_SHELL)
    _declarations = PluginState[dict[RegistrationState, tuple[UvTool, ...]]](dict)
    _lock = PluginState(asyncio.Lock)

    def __init__(
        self, *, allow: Sequence[UvTool] | None = None, timeout_seconds: float = 120.0
    ) -> None:
        allowed = None if allow is None else tuple(allow)
        super().__init__(config=_Config(allow=allowed, timeout_seconds=timeout_seconds))

    @override
    def instructions(self) -> str:
        return (
            "Call list_installables to discover sandbox CLIs, then ensure_installable with "
            "the listed name and version before using a required CLI. To declare CLIs in a "
            "plugin, import UvTool and installables from harnessed.experimental. Decorate a "
            "synchronous method with @installables and return a list of UvTool(package_name) "
            "or UvTool(package_name, version) values."
        )

    def review_execution(self, action: StrEnum | None) -> ShellExecution | None:
        if action is _Action.ENSURE and isinstance(self._shell, ShellExecutionProvider):
            return self._shell.shell_execution(Path())
        return None

    def register(self, tools: Sequence[UvTool], *, owner: PluginScope) -> None:
        """Publish declarations only while their contributing activation is visible."""
        declarations = self._declarations
        entries = tuple(tools)
        claimed = {item.name: item for item in chain.from_iterable(declarations.values())}
        for item in entries:
            if not isinstance(item, UvTool):
                raise TypeError("@installables must return UvTool declarations")
            previous = claimed.setdefault(item.name, item)
            if previous != item:
                raise PluginConflict(
                    f"Conflicting installables: {previous.requirement} and {item.requirement}"
                )

        def install(state: RegistrationState) -> Callable[[], object]:
            declarations[state] = entries
            return lambda: declarations.pop(state)

        owner.register(install)

    @tool(readonly=True)
    async def list_installables(self) -> tuple[UvTool, ...]:
        """List allowed sandbox CLI requirements from active plugins without running commands."""
        return self._available()

    @tool(action=_Action.ENSURE, timeout_seconds=600)
    async def ensure_installable(self, name: _Name, version: _Version | None = None) -> str:
        """Install one listed CLI with uv in the sandbox. Supply the exact version if listed."""
        requested = UvTool(name, version)
        async with self._lock:
            # A waiting call must not follow a replacement to a different requirement.
            if requested not in self._available():
                raise ToolError(
                    f"{requested.requirement} is not available. Check list_installables."
                )
            # uv checks the actual tool environment, including changes made through Shell.
            argv = [
                "uv",
                "tool",
                "install",
                "--no-config",
                "--no-python-downloads",
                "--no-build",
                "--",
                requested.requirement,
            ]
            try:
                result = await self._shell.run(
                    argv, cwd=Path(), timeout_seconds=self.config.timeout_seconds
                )
            except FileNotFoundError as error:
                raise ToolError("The sandbox must have uv on PATH.") from error
            if result.returncode:
                raise ToolError(
                    f"uv tool install failed ({result.returncode}): {result.stderr.strip()}"
                )
            return f"{requested.requirement} is installed in the sandbox."

    def _available(self) -> tuple[UvTool, ...]:
        allowed = self.config.allow
        active = (entries for state, entries in self._declarations.items() if state.active)
        visible = (
            item for item in chain.from_iterable(active) if allowed is None or item in allowed
        )
        return tuple(dict.fromkeys(visible))


class _Declarations:
    needs = (Installables,)

    def mount(self, scope: Scope, callback: Callable[[], Sequence[UvTool]]) -> None:
        scope[Installables].register(callback(), owner=scope.plugin_scope)


def installables[F: Callable[..., Sequence[UvTool]]](provider: F) -> F:
    """Declare a synchronous plugin method contributing CLI requirements at activation."""
    if inspect.iscoroutinefunction(provider) or inspect.isasyncgenfunction(provider):
        raise TypeError("@installables requires a synchronous provider")
    return registration(_Declarations())(provider)
