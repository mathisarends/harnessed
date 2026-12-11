import asyncio
import json
import re
import warnings
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from pathlib import Path
from typing import Annotated, NoReturn, Self

import httpx2
from jsonschema import Draft202012Validator, ValidationError
from jsonschema.protocols import Validator
from jsonschema.validators import validator_for
from mcp.types import (
    CallToolResult,
    ImageContent,
    TextContent,
    Tool,
)
from pydantic import Field
from pydantic import ValidationError as ModelValidationError
from referencing import Registry
from referencing.exceptions import NoSuchResource

from harnessed.kernel import PluginScope, needs
from harnessed.models import (
    ContentPart,
    ExternalExecution,
    ImagePart,
    TextPart,
    ToolDefinition,
    ToolResult,
    ToolStatus,
)
from harnessed.models.values import to_dict
from harnessed.prompts import SystemPromptStore
from harnessed.runtime.plugin import Plugin, PluginConfig
from harnessed.skills import SkillRegistry
from harnessed.tools import (
    ToolAnnotations,
    ToolContext,
    ToolError,
    ToolIcon,
    ToolPresentation,
    ToolRegistry,
    ToolSpec,
)

from .skills import discover_skills
from .tasks import tool_deadline
from .transport import HTTP, Connection, MCPInputHandlers, MCPTransport, Stdio

_NO_INPUT = MCPInputHandlers()


class MCPConfig(PluginConfig):
    server_name: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$", max_length=32)]
    include_tools: tuple[str, ...] | None = None
    readonly_tools: tuple[str, ...] = ()
    startup_timeout_seconds: Annotated[float, Field(gt=0)] = 10.0
    call_timeout_seconds: Annotated[float, Field(gt=0)] = 60.0
    task_timeout_seconds: Annotated[float, Field(gt=0)] = 600.0
    skills: bool = False
    server_instructions: bool = False
    parallel: bool = False
    deferred: bool = False


class MCP(Plugin[MCPConfig]):
    """Consume one external MCP server's tools through the Harnessed runtime.

    Construction performs no I/O. Each session or runtime mount owns a fresh
    connection and a fixed tool catalog. Server annotations never grant local
    readonly status; configure trusted tools explicitly with readonly_tools.
    ``deferred=True`` declares every tool of the server without its schema until
    ``ToolSearch`` reveals it.
    """

    registry = needs(ToolRegistry)

    def __init__(
        self,
        name: str,
        *,
        transport: MCPTransport,
        include_tools: Iterable[str] | None = None,
        readonly_tools: Iterable[str] = (),
        actions: Mapping[str, StrEnum] | None = None,
        startup_timeout_seconds: float = 10.0,
        call_timeout_seconds: float = 60.0,
        task_timeout_seconds: float = 600.0,
        skills: bool = False,
        server_instructions: bool = False,
        input_handlers: MCPInputHandlers = _NO_INPUT,
        parallel: bool = False,
        deferred: bool = False,
    ) -> None:
        config = MCPConfig(
            server_name=name,
            include_tools=None if include_tools is None else _tool_names(include_tools),
            readonly_tools=_tool_names(readonly_tools),
            startup_timeout_seconds=startup_timeout_seconds,
            call_timeout_seconds=call_timeout_seconds,
            task_timeout_seconds=task_timeout_seconds,
            skills=skills,
            server_instructions=server_instructions,
            parallel=parallel,
            deferred=deferred,
        )
        super().__init__(name=f"mcp:{name}", config=config)
        self.actions = dict(actions) if actions is not None else {}
        self.transport = transport
        self.input_handlers = input_handlers

    @classmethod
    def stdio(
        cls,
        name: str,
        *,
        command: str,
        args: Iterable[str] = (),
        env: Mapping[str, str] | None = None,
        cwd: str | Path | None = None,
        include_tools: Iterable[str] | None = None,
        readonly_tools: Iterable[str] = (),
        actions: Mapping[str, StrEnum] | None = None,
        startup_timeout_seconds: float = 10.0,
        call_timeout_seconds: float = 60.0,
        task_timeout_seconds: float = 600.0,
        skills: bool = False,
        server_instructions: bool = False,
        input_handlers: MCPInputHandlers = _NO_INPUT,
        parallel: bool = False,
        deferred: bool = False,
    ) -> Self:
        """Consume an installed stdio server through a client-owned subprocess."""
        if isinstance(args, str):
            raise TypeError("MCP process args must be a collection, not a command string")
        transport = Stdio(
            command,
            tuple(args),
            None if env is None else dict(env),
            None if cwd is None else str(cwd),
        )
        return cls(
            name,
            actions=actions,
            transport=transport,
            input_handlers=input_handlers,
            include_tools=include_tools,
            readonly_tools=readonly_tools,
            startup_timeout_seconds=startup_timeout_seconds,
            call_timeout_seconds=call_timeout_seconds,
            skills=skills,
            task_timeout_seconds=task_timeout_seconds,
            server_instructions=server_instructions,
            parallel=parallel,
            deferred=deferred,
        )

    @classmethod
    def http(
        cls,
        name: str,
        *,
        url: str,
        headers: Mapping[str, str] | None = None,
        auth: httpx2.Auth | str | None = None,
        include_tools: Iterable[str] | None = None,
        readonly_tools: Iterable[str] = (),
        actions: Mapping[str, StrEnum] | None = None,
        startup_timeout_seconds: float = 10.0,
        call_timeout_seconds: float = 60.0,
        task_timeout_seconds: float = 600.0,
        skills: bool = False,
        server_instructions: bool = False,
        input_handlers: MCPInputHandlers = _NO_INPUT,
        parallel: bool = False,
        deferred: bool = False,
    ) -> Self:
        """Connect over HTTP with FastMCP bearer, OAuth or custom httpx2 authentication."""
        parsed = httpx2.URL(url)
        if parsed.scheme not in ("http", "https") or not parsed.host:
            raise ValueError("MCP HTTP URL must have an http(s) scheme and host")
        return cls(
            name,
            actions=actions,
            input_handlers=input_handlers,
            transport=HTTP(url, dict(headers if headers is not None else {}), auth),
            include_tools=include_tools,
            readonly_tools=readonly_tools,
            startup_timeout_seconds=startup_timeout_seconds,
            call_timeout_seconds=call_timeout_seconds,
            skills=skills,
            task_timeout_seconds=task_timeout_seconds,
            server_instructions=server_instructions,
            parallel=parallel,
            deferred=deferred,
        )

    async def setup(self, scope: PluginScope) -> None:
        await self.register_mcp_tools(scope, self.registry)

    async def register_mcp_tools(self, scope: PluginScope, registry: ToolRegistry) -> None:
        """Open an independent connection whose tools share the contributing plugin's lifetime."""
        connection = Connection(
            self.transport,
            self.config.server_name,
            skills=self.config.skills,
            handlers=self.input_handlers,
        )
        scope.effect(connection.aclose)
        async with asyncio.timeout(self.config.startup_timeout_seconds):
            client = await connection.start()
            catalog = await _catalog(connection)
            if self.config.skills:
                entries = await discover_skills(connection, scope.owner_name)
                await scope[SkillRegistry].register_discovered(entries, owner=scope)
            if self.config.server_instructions and client.instructions:
                scope[SystemPromptStore].section(client.instructions, owner=scope)
        self._register_tools(scope, registry, connection=connection, catalog=catalog)

    def _register_tools(
        self,
        scope: PluginScope,
        registry: ToolRegistry,
        *,
        connection: Connection,
        catalog: Mapping[str, Tool],
    ) -> None:
        selected = self.config.include_tools
        requested = set(selected or ()) | set(self.config.readonly_tools) | self.actions.keys()
        if missing := requested - catalog.keys():
            raise ValueError(f"MCP server omitted configured tools: {sorted(missing)}")
        # The server chooses between a foreground result and a task after submission.
        timeout_seconds = self.config.call_timeout_seconds + self.config.task_timeout_seconds
        for name, tool in catalog.items():
            if selected is not None and name not in selected:
                continue
            remote = _RemoteTool(
                connection,
                tool,
                _validator(tool.input_schema),
                None if tool.output_schema is None else _validator(tool.output_schema),
                self.config,
            )
            registry.register_external(
                ToolDefinition(
                    _tool_name(self.config.server_name, name),
                    tool.description or "",
                    tool.input_schema,
                ),
                remote.invoke,
                execution=ExternalExecution(server=self.config.server_name, tool=name),
                owner=scope,
                reachable=lambda: connection.active,
                spec=ToolSpec(
                    timeout_seconds=timeout_seconds,
                    parallel=self.config.parallel,
                    readonly=name in self.config.readonly_tools,
                    action=self.actions.get(name),
                    presentation=_presentation(tool),
                    deferred=self.config.deferred,
                ),
            )


async def _catalog(connection: Connection) -> dict[str, Tool]:
    client = connection.client
    capabilities = client.server_capabilities
    if capabilities is not None and capabilities.tools is None:
        return {}
    catalog: dict[str, Tool] = {}
    cursor: str | None = None
    seen_cursors: set[str] = set()
    while True:
        page = await connection.request(client.list_tools_mcp(cursor=cursor))
        for tool in page.tools:
            if tool.name in catalog:
                raise ValueError(f"Duplicate MCP tool: {tool.name!r}")
            catalog[tool.name] = tool
        cursor = page.next_cursor
        if cursor is None:
            break
        if cursor in seen_cursors:
            raise ValueError("MCP tools/list repeated a pagination cursor")
        seen_cursors.add(cursor)
    return catalog


def _tool_names(names: Iterable[str]) -> tuple[str, ...]:
    if isinstance(names, str):
        raise TypeError("MCP tool selections must be collections of names, not strings")
    return tuple(names)


def _no_remote_schema(uri: str) -> NoReturn:
    raise NoSuchResource(ref=uri)


def _validator(schema: Mapping[str, object]) -> Validator:
    # Schema validation must never fetch URLs supplied by a remote server.
    value = to_dict(schema)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            kind = validator_for(value) if "$schema" in value else Draft202012Validator
    except DeprecationWarning as error:
        raise ValueError("Unsupported MCP JSON Schema dialect") from error
    kind.check_schema(value)
    return kind(value, registry=Registry(retrieve=_no_remote_schema))


def _presentation(tool: Tool) -> ToolPresentation:
    meta = tool.meta if tool.meta is not None else {}
    fastmcp_meta = meta.get("fastmcp")
    tags = fastmcp_meta.get("tags", ()) if isinstance(fastmcp_meta, Mapping) else ()
    return ToolPresentation(
        title=tool.title,
        tags=tags,
        icons=tuple(
            ToolIcon(
                src=icon.src,
                mime_type=icon.mime_type,
                sizes=tuple(icon.sizes if icon.sizes is not None else ()),
            )
            for icon in (tool.icons if tool.icons is not None else ())
        ),
        annotations=None
        if tool.annotations is None
        else ToolAnnotations(
            read_only_hint=tool.annotations.read_only_hint,
            destructive_hint=tool.annotations.destructive_hint,
            idempotent_hint=tool.annotations.idempotent_hint,
            open_world_hint=tool.annotations.open_world_hint,
        ),
        meta=meta,
    )


def _tool_name(server: str, remote: str) -> str:
    name = f"{server}__{re.sub(r'[^A-Za-z0-9_-]', '_', remote)}"
    if len(name) > 64:
        name = f"{name[:51]}_{sha256(remote.encode()).hexdigest()[:12]}"
    return name


def _result(result: CallToolResult) -> ToolResult:
    parts: list[ContentPart] = []
    for block in result.content:
        if isinstance(block, TextContent):
            parts.append(TextPart(block.text))
        elif isinstance(block, ImageContent):
            parts.append(ImagePart(f"data:{block.mime_type};base64,{block.data}"))
        else:
            raise ToolError(f"Unsupported MCP result content: {block.type}")
    if result.structured_content is not None:
        # Keep server JSON even when the server also supplies a textual summary.
        text = json.dumps(result.structured_content, ensure_ascii=False, allow_nan=False)
        if not any(isinstance(part, TextPart) and part.text == text for part in parts):
            parts.append(TextPart(text))
    return ToolResult(tuple(parts), ToolStatus.ERROR if result.is_error else ToolStatus.OK)


@dataclass(frozen=True)
class _RemoteTool:
    connection: Connection
    tool: Tool
    input_validator: Validator
    output_validator: Validator | None
    config: MCPConfig

    async def invoke(self, arguments: Mapping[str, object], context: ToolContext) -> ToolResult:
        if not self.connection.active:
            return ToolResult.unavailable("MCP connection closed; remount the plugin to reconnect")
        payload = to_dict(arguments)
        try:
            self.input_validator.validate(payload)
        except ValidationError as error:
            raise ToolError(f"Invalid MCP tool arguments: {error.message}") from error

        async def on_progress(progress: float, total: float | None, message: str | None) -> None:
            text = message or (f"{progress}/{total}" if total is not None else str(progress))
            await context.progress(text)

        try:
            async with tool_deadline(
                context,
                call_timeout_seconds=self.config.call_timeout_seconds,
                task_timeout_seconds=self.config.task_timeout_seconds,
            ):
                client = self.connection.client
                result = await self.connection.request(
                    client.call_tool_mcp(self.tool.name, payload, progress_handler=on_progress)
                )
        except ModelValidationError as error:
            await self.connection.aclose()
            raise ToolError("MCP server returned an invalid tool response") from error
        except (asyncio.CancelledError, Exception):
            # A cancelled request or broken protocol also invalidates parallel waiters.
            await self.connection.aclose()
            raise
        if not result.is_error and self.output_validator is not None:
            if result.structured_content is None:
                raise ToolError("MCP tool omitted its declared structured output")
            try:
                self.output_validator.validate(result.structured_content)
            except ValidationError as error:
                raise ToolError("MCP tool returned invalid structured output") from error
        return _result(result)
