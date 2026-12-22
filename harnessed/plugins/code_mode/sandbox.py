import asyncio
import re
from collections.abc import Mapping
from dataclasses import dataclass

from harnessed.errors import ExtraNotInstalled
from harnessed.kernel import PluginScope
from harnessed.tools.arguments import tool_result_content

from .calls import HostFunction

try:
    from pydantic_monty import (
        AsyncMonty,
        AsyncMontySession,
        MontyError,
        MontyRuntimeError,
        MontySyntaxError,
        ResourceLimits,
    )
except ModuleNotFoundError as missing:
    raise ExtraNotInstalled(
        "Install the code-mode extra with: uv add 'harnessed[code-mode]'"
    ) from missing

_MAX_PRINTED_CHARS = 1_000_000
_MISSING_NAME = re.compile(r"name '(\w+)' is not defined")


@dataclass(frozen=True, slots=True)
class ScriptOutcome:
    printed: str
    value: object = None
    error: str | None = None
    missing_name: str | None = None

    @property
    def text(self) -> str:
        printed = self.printed.rstrip()
        if self.value is None:
            return printed or "The script finished without output."
        value = tool_result_content(self.value)
        return f"{printed}\n{value}" if printed else value


class ScriptRunner:
    def __init__(
        self, scope: PluginScope, *, timeout_seconds: float, max_memory_bytes: int
    ) -> None:
        self._scope = scope
        self._limits: ResourceLimits = {
            "max_feed_duration_secs": timeout_seconds,
            "max_total_sleep_secs": timeout_seconds,
            "max_memory": max_memory_bytes,
        }
        self._pool: AsyncMonty | None = None
        self._starting = asyncio.Lock()

    async def __call__(self, code: str, functions: Mapping[str, HostFunction]) -> ScriptOutcome:
        pool = await self._started()
        printed = _Printed()
        try:
            async with pool.checkout(limits=self._limits) as session:
                value = await _feed(session, code, functions, printed=printed)
        except MontyRuntimeError as error:
            message = error.display("traceback")
            missing = _MISSING_NAME.search(str(error))
            name = missing.group(1) if missing is not None else None
            return ScriptOutcome(printed.text, error=message, missing_name=name)
        except MontySyntaxError as error:
            return ScriptOutcome(printed.text, error=error.display("traceback"))
        except MontyError as error:
            return ScriptOutcome(printed.text, error=f"{type(error).__name__}: {error}")
        return ScriptOutcome(printed.text, value)

    async def _started(self) -> AsyncMonty:
        async with self._starting:
            if self._pool is None:
                self._pool = await self._scope.enter(AsyncMonty())
            return self._pool


class _Printed:
    def __init__(self) -> None:
        self._parts: list[str] = []
        self._left = _MAX_PRINTED_CHARS

    def __call__(self, _stream: str, text: str) -> None:
        if self._left <= 0:
            return
        self._parts.append(text[: self._left])
        self._left -= len(text)
        if self._left <= 0:
            self._parts.append(f"\n[Output stopped after {_MAX_PRINTED_CHARS:,} characters]")

    @property
    def text(self) -> str:
        return "".join(self._parts)


async def _feed(
    session: AsyncMontySession,
    code: str,
    functions: Mapping[str, HostFunction],
    *,
    printed: _Printed,
) -> object:
    lookup = dict(functions)
    try:
        return await session.feed_run(code, external_lookup=lookup, print_callback=printed)
    except MontySyntaxError:
        unescaped = code.replace("\\n", "\n")
        if "\n" in code.strip() or unescaped == code:
            raise
    return await session.feed_run(unescaped, external_lookup=lookup, print_callback=printed)
