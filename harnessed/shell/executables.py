import asyncio
from collections.abc import Callable, Sequence
from functools import partial
from itertools import chain
from pathlib import Path
from shutil import which

from harnessed.errors import DeclarationError, ExecutableError, PluginConflict
from harnessed.kernel import PluginScope, RegistrationState, run_sync
from harnessed.plugin import Executable

from .contracts import ShellBackend
from .local import LocalShell

_INSTALL_SECONDS = 540.0
_CHECK_SECONDS = 30.0
_MAX_OUTPUT_CHARS = 2000


class WorkspaceExecutables:
    def __init__(self, shell: ShellBackend, *, installs: bool = False) -> None:
        self._shell = shell
        self._installs = installs
        self._claims: dict[RegistrationState, tuple[Executable, ...]] = {}
        self._lines: dict[str, str | None] = {}
        self._lock = asyncio.Lock()

    async def prepare(
        self, executables: Sequence[Executable], *, replacing: Sequence[Executable] = ()
    ) -> tuple[str, ...]:
        for executable in executables:
            if not isinstance(executable, Executable):
                raise DeclarationError("executables() must return Executable values")
        async with self._lock:
            self._check_conflicts(executables, replacing)
            deadline = asyncio.get_running_loop().time() + _INSTALL_SECONDS
            installed: list[str] = []
            for executable in executables:
                if await self._ensure(executable, deadline):
                    installed.append(executable.name)
            return tuple(installed)

    def claim(self, executables: Sequence[Executable], *, owner: PluginScope) -> None:
        claims = self._claims

        def install(state: RegistrationState) -> Callable[[], object]:
            claims[state] = tuple(executables)
            return lambda: claims.pop(state)

        owner.register(install)

    def _check_conflicts(
        self, executables: Sequence[Executable], replacing: Sequence[Executable]
    ) -> None:
        active = (claimed for state, claimed in self._claims.items() if state.active)
        lines = {
            claimed.name: claimed.install
            for claimed in chain.from_iterable(active)
            if claimed.install is not None and claimed not in replacing
        }
        for executable in executables:
            line = lines.get(executable.name, executable.install)
            if executable.install is not None and line != executable.install:
                raise PluginConflict(
                    f"Another plugin installs {executable.name!r} with {line!r}, "
                    f"not with {executable.install!r}"
                )

    async def _ensure(self, executable: Executable, deadline: float) -> bool:
        name = executable.name
        line = executable.install
        known = self._lines.get(name)
        if name in self._lines and line in (None, known):
            return False
        outdated = self._installs and known is not None
        if not outdated and await self._available(name):
            self._lines[name] = line
            return False
        if line is None:
            raise ExecutableError(f"The command {name!r} is missing and has no install line")
        if not self._installs:
            raise ExecutableError(
                f"The command {name!r} is missing. Only a sandbox runs install lines; "
                f"install it here with: {line}"
            )
        await self._install(name, line, deadline)
        self._lines[name] = line
        return True

    async def _install(self, name: str, line: str, deadline: float) -> None:
        remaining_seconds = deadline - asyncio.get_running_loop().time()
        try:
            result = await self._shell.run(
                ["sh", "-c", line], cwd=Path(), timeout_seconds=max(remaining_seconds, 1.0)
            )
        except TimeoutError as error:
            raise ExecutableError(
                f"Installing {name!r} did not finish within {_INSTALL_SECONDS:g} seconds: {line}"
            ) from error
        if result.returncode:
            output = f"{result.stdout}\n{result.stderr}".strip()
            raise ExecutableError(
                f"Installing {name!r} failed with exit code {result.returncode}: {line}\n"
                f"{output[-_MAX_OUTPUT_CHARS:]}"
            )
        if not await self._available(name):
            raise ExecutableError(f"The command {name!r} is still missing after: {line}")

    async def _available(self, name: str) -> bool:
        if isinstance(self._shell, LocalShell):
            env = self._shell.options.env
            path = None if env is None else env.get("PATH", "")
            found = await run_sync(partial(which, name, path=path))
            return found is not None
        result = await self._shell.run(
            ["sh", "-c", 'command -v "$1"', "sh", name],
            cwd=Path(),
            timeout_seconds=_CHECK_SECONDS,
        )
        return result.returncode == 0
