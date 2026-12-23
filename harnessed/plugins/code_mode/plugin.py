from collections.abc import Sequence
from dataclasses import replace
from typing import Annotated, override

from pydantic import Field

from harnessed.hooks import Next, PrepareRequest, ReviewToolResult
from harnessed.kernel import Inject, PluginScope, hook, needs
from harnessed.models import ModelRequest, ToolDefinition, ToolKind, ToolResult
from harnessed.plugin import Plugin, PluginConfig
from harnessed.prompts import SystemPromptStore
from harnessed.tools import (
    OfferedTool,
    ToolContext,
    ToolError,
    ToolInfo,
    ToolReference,
    ToolRegistry,
    ToolRouting,
    ToolSelector,
    ToolSpec,
    tool_selector,
)
from harnessed.tools.decorator import declare_tool

from .calls import ScriptCalls
from .catalog import ScriptCatalog
from .sandbox import ScriptOutcome, ScriptRunner

_SKILL_TOOLS = frozenset({"load_skill", "read_skill_file"})
_STARTUP_ALLOWANCE_SECONDS = 10.0
_DESCRIPTION = """\
Run a Python script that calls your tools.

The system prompt lists the functions a script can call. Rules:
- Await every call and pass arguments by keyword: orders = await list_orders(status="open").
- Run independent calls together: await asyncio.gather(...), after import asyncio.
- Do as much as you can in one script: loop, filter and combine results there.
- You see only what the script prints and the value of its last expression. Return what you \
need, not everything you read.
- A failed or denied call raises an exception with the reason. Earlier calls stay done.
- Every script starts empty. It has parts of the standard library such as json, re, math and \
datetime, but no files, network or packages of its own."""


class CodeModeConfig(PluginConfig):
    timeout_seconds: Annotated[float, Field(gt=0)] = 30.0
    max_calls: Annotated[int, Field(ge=1)] = 100
    max_memory_bytes: Annotated[int, Field(ge=1_000_000)] = 128_000_000
    max_catalog_chars: Annotated[int, Field(ge=0)] = 24_000


_DEFAULTS = CodeModeConfig()


class CodeMode(Plugin[CodeModeConfig], slot="code_mode"):
    registry = needs(ToolRegistry)
    prompt = needs(SystemPromptStore)

    def __init__(
        self,
        *,
        direct: Sequence[ToolSelector] = (),
        timeout_seconds: float = _DEFAULTS.timeout_seconds,
        max_calls: int = _DEFAULTS.max_calls,
        max_memory_bytes: int = _DEFAULTS.max_memory_bytes,
        max_catalog_chars: int = _DEFAULTS.max_catalog_chars,
    ) -> None:
        super().__init__(
            config=CodeModeConfig(
                timeout_seconds=timeout_seconds,
                max_calls=max_calls,
                max_memory_bytes=max_memory_bytes,
                max_catalog_chars=max_catalog_chars,
            )
        )
        self.direct = tuple(tool_selector(selector) for selector in direct)

    @override
    async def setup(self, scope: PluginScope) -> None:
        for selector in self.recipe.direct:
            if isinstance(selector, ToolReference):
                self.registry.reference(selector, owner=scope)
        scope.provide(ToolRouting, ToolRouting(self._is_direct))
        self._offered: tuple[OfferedTool, ...] = ()
        self._catalog = self._build_catalog(())
        self._run_script = ScriptRunner(
            scope,
            timeout_seconds=self.config.timeout_seconds,
            max_memory_bytes=self.config.max_memory_bytes,
        )
        self.prompt.track(lambda: self._current_catalog().sections(), owner=scope)

    @declare_tool(
        ToolSpec(
            kind=ToolKind.DISPATCH,
            deferred=False,
            description=_DESCRIPTION,
            timeout_seconds=lambda self: self.config.timeout_seconds + _STARTUP_ALLOWANCE_SECONDS,
        )
    )
    async def run_code(
        self,
        code: Annotated[str, Field(min_length=1, description="The script to run")],
        *,
        context: Inject[ToolContext],
    ) -> str:
        catalog = self._current_catalog()
        calls = ScriptCalls(context, catalog, max_calls=self.config.max_calls)
        outcome = await self._run_script(code, calls.functions())
        if outcome.error is not None:
            raise ToolError(_failure(outcome, catalog))
        if calls.unfinished:
            names = ", ".join(calls.unfinished)
            raise ToolError(
                f"The script ended before these calls finished: {names}. Await every call."
            )
        return outcome.text

    @hook(PrepareRequest)
    async def _offer_direct_tools(
        self, _event: PrepareRequest, next_: Next[ModelRequest]
    ) -> ModelRequest:
        request = await next_()
        catalog = self._current_catalog()
        required = request.tool_requirement.name
        offered = [
            tool for tool in request.tools if tool.name == required or tool.name not in catalog
        ]
        found_by_search = any(tool.deferred for tool in request.tools)
        if found_by_search and not any(tool.deferred for tool in offered):
            offered = [_plain_search(tool) for tool in offered]
        return replace(request, tools=tuple(offered))

    @hook(ReviewToolResult)
    async def _show_found_signatures(
        self, event: ReviewToolResult, next_: Next[ToolResult]
    ) -> ToolResult:
        result = await next_()
        if event.tool is None or event.tool.definition.kind is not ToolKind.TOOL_SEARCH:
            return result
        catalog = self._current_catalog()
        found = [name for name in result.revealed_tools if name in catalog]
        if not found:
            return result
        text = f"Found {len(found)} functions for run_code:\n{catalog.describe(found)}"
        direct = tuple(name for name in result.revealed_tools if name not in catalog)
        if direct:
            text += f"\nTools you can call from the next step on: {', '.join(direct)}"
        return replace(result.with_text(text), revealed_tools=direct)

    def _current_catalog(self) -> ScriptCatalog:
        offered = self.registry.offered
        if offered != self._offered:
            self._offered = offered
            self._catalog = self._build_catalog(offered)
        return self._catalog

    def _build_catalog(self, offered: tuple[OfferedTool, ...]) -> ScriptCatalog:
        direct = {tool.info.definition.name for tool in offered if self._is_direct(tool.info)}
        return ScriptCatalog(
            (tool for tool in offered if tool.info.definition.name not in direct),
            direct=direct,
            max_chars=self.config.max_catalog_chars,
        )

    def _is_direct(self, tool: ToolInfo) -> bool:
        if tool.dispatches or tool.definition.kind is ToolKind.TOOL_SEARCH:
            return True
        if tool.definition.name in _SKILL_TOOLS:
            return True
        return any(tool.matches(item) for item in self.recipe.direct)


def _plain_search(tool: ToolDefinition) -> ToolDefinition:
    if tool.kind is ToolKind.TOOL_SEARCH:
        return replace(tool, kind=ToolKind.FUNCTION)
    return tool


def _failure(outcome: ScriptOutcome, catalog: ScriptCatalog) -> str:
    parts = [f"The script failed.\n{outcome.error}"]
    if outcome.missing_name is not None:
        hint = catalog.hint(outcome.missing_name)
        if hint is not None:
            parts.append(hint)
    if outcome.printed:
        parts.append(f"Output before the error:\n{outcome.printed.rstrip()}")
    return "\n\n".join(parts)
