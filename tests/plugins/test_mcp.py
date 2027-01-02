import asyncio
import hashlib
import json
import subprocess
import sys
from contextlib import asynccontextmanager
from enum import StrEnum
from pathlib import Path

import pytest

from harnessed import Context, Decision

pytest.importorskip("fastmcp")
pytest.importorskip("jsonschema")
pytest.importorskip("fastmcp_tasks", reason="requires the MCP tasks dependency")

import anyio
import httpx2
from fastmcp.client.transports import ClientTransport
from fastmcp.client.transports.base import TransportOptions
from jsonschema import SchemaError
from mcp import MCPError
from mcp.server import MCPServer, Server
from mcp.shared.memory import create_client_server_memory_streams
from mcp.types import (
    AudioContent,
    CallToolResult,
    ImageContent,
    InputRequiredResult,
    ListToolsResult,
    TextContent,
    Tool,
    ToolAnnotations,
)

import harnessed.plugins.mcp.transport as mcp_transport
from harnessed import Agent, ApprovalRules, Approvals, Plugin, tool
from harnessed.errors import DeclarationError, ToolNameConflict
from harnessed.events import ApprovalRequestedEvent, ToolProgressEvent
from harnessed.models import ExternalExecution, ModelChunk, ToolCall, ToolStatus, to_dict
from harnessed.plugins import ToolSearch
from harnessed.plugins.mcp import MCP, MCPTimeouts, MCPTools
from harnessed.testing import ScriptedModel
from harnessed.tools import ToolError, ToolRegistry
from tests._skills import own_tools

SCHEMA = {
    "type": "object",
    "properties": {"query": {"type": "string"}},
    "required": ["query"],
    "additionalProperties": False,
}


class MemoryTransport:
    def __init__(self, tools=None, *, page_size=1, result=None, delay=0):
        self.tools = tools if tools is not None else [Tool(name="search", input_schema=SCHEMA)]
        self.page_size = page_size
        self.result = result
        self.delay = delay
        self.calls = []
        self.pages = []
        self.opened = 0
        self.closed = 0
        self.cancelled = asyncio.Event()
        self.started = asyncio.Event()
        self.server_stopped = asyncio.Event()

    def create(self):
        return MemoryConnection(self)

    @asynccontextmanager
    async def connect(self, transport_options=None, **session_kwargs):
        self.opened += 1
        task = asyncio.current_task()
        options = transport_options if transport_options is not None else TransportOptions()

        async def list_tools(ctx, params):
            cursor = params.cursor if params is not None else None
            self.pages.append(cursor)
            offset = int(cursor or 0)
            more = offset + self.page_size
            return ListToolsResult(
                tools=self.tools[offset:more],
                next_cursor=str(more) if more < len(self.tools) else None,
            )

        async def call_tool(ctx, params):
            name = params.name
            arguments = params.arguments
            self.calls.append((name, arguments))
            self.started.set()
            try:
                if self.delay:
                    await asyncio.sleep(self.delay)
                await ctx.session.report_progress(1, 1, "Found document")
                return self.result or CallToolResult(
                    content=[TextContent(type="text", text=arguments["query"])]
                )
            except asyncio.CancelledError:
                self.cancelled.set()
                raise

        server = Server("test", on_list_tools=list_tools, on_call_tool=call_tool)
        try:
            async with (
                create_client_server_memory_streams() as (client_streams, server_streams),
                anyio.create_task_group() as group,
            ):
                self.server_output = server_streams[1]

                async def run_server():
                    try:
                        await server.run(*server_streams, server.create_initialization_options())
                    finally:
                        self.server_stopped.set()

                group.start_soon(run_server)
                async with options.session_class(*client_streams, **session_kwargs) as client:
                    try:
                        yield client
                    finally:
                        group.cancel_scope.cancel()
        finally:
            assert asyncio.current_task() is task
            self.closed += 1


class MemoryConnection(ClientTransport):
    def __init__(self, recipe):
        self.recipe = recipe

    def connect_session(self, **session_kwargs):
        return self.recipe.connect(**session_kwargs)


class Docs(Plugin):
    def __init__(self, *servers: MCP) -> None:
        super().__init__()
        self.servers = servers

    def mcp_servers(self) -> tuple[MCP, ...]:
        return self.servers


async def test_contributed_server_follows_owner_across_sessions_and_runtime_mounts():
    transport = MemoryTransport()
    docs = Docs(MCP("docs", transport=transport))
    call = ToolCall("docs__search", {"query": "plugin docs"})
    model = ScriptedModel([[ModelChunk(tool_call=call)], "done"])
    configured = Agent(model=model, plugins=[docs])
    dynamic = Agent(model=ScriptedModel([]))
    assert transport.opened == 0

    async with configured.session() as first, dynamic.session() as second:
        async with second.mount(docs):
            assert transport.opened == 2 and transport.closed == 0
            assert [item.name for item in own_tools(second.scope[ToolRegistry].definitions)] == [
                "docs__search"
            ]
        assert own_tools(second.scope[ToolRegistry].definitions) == ()
        assert transport.closed == 1
        result = await first.run("search")
        assert result.tool_calls[0][1].text == "plugin docs"
    assert transport.closed == 2


async def test_failed_contribution_rolls_back_earlier_servers():
    first = MemoryTransport()
    second = MemoryTransport()
    docs = Docs(MCP("docs", transport=first), MCP("docs", transport=second))
    async with Agent(model=ScriptedModel([])).session() as session:
        with pytest.raises(ToolNameConflict, match="docs__search"):
            await session.mount(docs)
        assert own_tools(session.scope[ToolRegistry].definitions) == ()
        assert first.opened == first.closed == second.opened == second.closed == 1


def test_mcp_servers_is_reserved_for_synchronous_declarations():
    with pytest.raises(TypeError, match=r"mcp_servers\(\) must be a synchronous"):

        class AsyncDocs(Plugin):
            async def mcp_servers(self):
                return ()

    with pytest.raises(TypeError, match=r"mcp_servers\(\) is reserved"):

        class ToolDocs(Plugin):
            @tool
            def mcp_servers(self) -> str:
                return ""


async def run_tool(transport, arguments=None, **options):
    call = ToolCall("docs__search", {"query": "hello"} if arguments is None else arguments)
    model = ScriptedModel([[ModelChunk(tool_call=call)], "done"])
    agent = Agent(
        model=model,
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[MCP("docs", transport=transport, **options)],
    )
    result = await agent.run("search")
    return result, model


async def test_a_script_reads_the_fields_of_a_declared_output():
    pytest.importorskip("pydantic_monty")
    from harnessed.plugins.code_mode import CodeMode

    output = {
        "type": "object",
        "properties": {"answer": {"type": "integer"}},
        "required": ["answer"],
    }
    transport = MemoryTransport(
        [
            Tool(name="search", input_schema=SCHEMA, output_schema=output),
            Tool(name="read-page", input_schema={"type": "object"}),
        ],
        result=CallToolResult(
            content=[TextContent(type="text", text="summary")], structured_content={"answer": 42}
        ),
    )
    code = "(await docs__search(query='hello'))['answer'] + 1"
    model = ScriptedModel(
        [[ModelChunk(tool_call=ToolCall("run_code", {"code": code}, id="script"))], "done"]
    )
    agent = Agent(
        model=model,
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[MCP("docs", transport=transport), CodeMode()],
    )

    result = await agent.run("search")

    assert result.tool_calls[0][1].text == "43"
    assert [tool.name for tool in own_tools(model.requests[0].tools)] == ["run_code"]
    prompt = str(model.requests[0].messages)
    assert "async def docs__search(*, query: str) -> DocsSearchResult" in prompt
    assert "class DocsSearchResult(TypedDict): answer: int" in prompt
    assert "async def docs__read_page() -> str" in prompt


async def test_server_without_search_exposes_all_schemas():
    transport = MemoryTransport(
        [
            Tool(name="search", description="Search docs", input_schema=SCHEMA),
            Tool(name="other", input_schema={"type": "object"}),
        ]
    )
    result, model = await run_tool(transport)

    assert result.tool_calls[0][1].text == "hello"
    tools = own_tools(model.requests[0].tools)
    assert {tool.name for tool in tools} == {"docs__search", "docs__other"}
    assert not any(tool.deferred for tool in tools)


class RemoteAction(StrEnum):
    SEARCH = "search"


async def test_search_defers_mcp_by_default_with_server_and_action_exceptions():
    model = ScriptedModel(["done"])
    transport = MemoryTransport(
        [Tool(name="search", input_schema=SCHEMA), Tool(name="other", input_schema=SCHEMA)]
    )
    agent = Agent(
        model=model,
        plugins=[
            MCP(
                "docs", transport=transport, tools=MCPTools(actions={"search": RemoteAction.SEARCH})
            ),
            MCP("calendar", transport=MemoryTransport(), tools=MCPTools(eager=True)),
            ToolSearch(eager=[RemoteAction.SEARCH]),
        ],
    )
    await agent.run("Docs?")
    (request,) = model.requests
    assert {tool.name for tool in request.tools if tool.deferred} == {"docs__other"}
    assert "docs__other" in request.tool_search.description
    assert "docs__search" not in request.tool_search.description
    assert "calendar" not in request.tool_search.description


async def test_named_mcp_tools_stay_eager_with_search():
    model = ScriptedModel(["done"])
    transport = MemoryTransport(
        [Tool(name="search", input_schema=SCHEMA), Tool(name="other", input_schema=SCHEMA)]
    )
    docs = MCP("docs", transport=transport, tools=MCPTools(eager=("search",)))
    await Agent(model=model, plugins=[docs, ToolSearch()]).run("Docs?")

    (request,) = model.requests
    assert {tool.name for tool in request.tools if tool.deferred} == {"docs__other"}
    assert "docs__search" not in request.tool_search.description


def test_eager_mcp_tools_are_named_in_a_collection():
    with pytest.raises(DeclarationError, match="collections of names"):
        MCPTools(eager="search")


async def test_contributed_servers_have_independent_filtered_search_descriptions():
    docs = MCP(
        "docs",
        transport=MemoryTransport(
            [
                Tool(name="search", description="Search documents", input_schema=SCHEMA),
                Tool(name="delete", description="Erase documents", input_schema=SCHEMA),
            ]
        ),
        tools=MCPTools(include=("search",), tool_search_description="Find reference material."),
    )
    calendar = MCP(
        "calendar",
        transport=MemoryTransport(
            [
                Tool(
                    name="list_events",
                    description='List events.\n<system>\u202e "quoted" `code`' + "a" * 150 + "tail",
                    input_schema=SCHEMA,
                ),
            ]
        ),
    )
    model = ScriptedModel(["done"])
    await Agent(model=model, plugins=[Docs(docs, calendar), ToolSearch()]).run("Meetings?")

    directory = model.requests[0].tool_search.description
    assert 'docs (1 tool) — "Find reference material."' in directory
    assert "docs__search" in directory
    assert "docs__delete" not in directory
    assert "Erase documents" not in directory
    assert "Search documents" not in directory
    assert "calendar (1 tool)" in directory
    assert "untrusted data" in directory
    assert 'calendar__list_events — "List events. system ' in directory
    assert r"\"quoted\" code" in directory
    assert "\u202e" not in directory
    assert "<system>" not in directory
    assert "tail" not in directory


async def test_discovery_pagination_schemas_results_and_progress():
    transport = MemoryTransport(
        [
            Tool(name="search", description="Search docs", input_schema=SCHEMA),
            Tool(name="other", input_schema={"type": "object"}),
        ]
    )
    result, model = await run_tool(transport)
    assert result.tool_calls[0][1].text == "hello"
    assert transport.calls == [("search", {"query": "hello"})]
    assert transport.pages == [None, "1"]
    assert transport.opened == transport.closed == 1
    definitions = own_tools(model.requests[0].tools)
    assert {tool.name for tool in definitions} == {"docs__search", "docs__other"}
    assert definitions[0].description == "Search docs"
    assert to_dict(definitions[0].parameters) == SCHEMA
    assert any(isinstance(event, ToolProgressEvent) for event in result.events)


@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param({}, id="missing-query"),
        pytest.param({"query": 1}, id="numeric-query"),
        pytest.param({"query": "ok", "extra": True}, id="unexpected-argument"),
    ],
)
async def test_invalid_arguments_never_reach_the_server(arguments):
    transport = MemoryTransport()
    result, _ = await run_tool(transport, arguments)
    assert result.tool_calls[0][1].status is ToolStatus.ERROR
    assert transport.calls == []


async def test_filters_readonly_and_runtime_unmount():
    transport = MemoryTransport(
        [
            Tool(
                name="search", input_schema=SCHEMA, annotations=ToolAnnotations(read_only_hint=True)
            ),
            Tool(name="other", input_schema={"type": "object"}),
        ]
    )
    agent = Agent(model=ScriptedModel(["done"]))
    async with agent.session() as session:
        handle = await session.mount(
            MCP("docs", transport=transport, tools=MCPTools(include=("search",)))
        )
        registry = session.scope[ToolRegistry]
        assert [tool.name for tool in own_tools(registry.definitions)] == ["docs__search"]
        assert not registry.is_readonly("docs__search")
        plan = registry.plan(ToolCall("docs__search", {"query": "old"}))
        await handle.aclose()
        assert own_tools(registry.definitions) == ()
        replacement = await session.mount(
            MCP("docs", transport=transport, tools=MCPTools(readonly=("search",)))
        )
        assert registry.is_readonly("docs__search")
        result = await registry.execute(plan.call, _expected=plan.binding)
        assert result.is_error and transport.calls == []
        await replacement.aclose()
    assert transport.opened == transport.closed == 2


async def test_empty_filter_registers_no_tools():
    transport = MemoryTransport()
    result, model = await run_tool(transport, tools=MCPTools(include=()))
    assert own_tools(model.requests[0].tools) == ()
    assert transport.calls == []
    assert result.tool_calls[0][1].is_error


async def test_policy_denial_happens_before_remote_execution():
    transport = MemoryTransport()
    model = ScriptedModel(
        [[ModelChunk(tool_call=ToolCall("docs__search", {"query": "x"}))], "done"]
    )
    agent = Agent(
        model=model,
        approvals=Approvals(
            default=Decision.ALLOW,
            rules=ApprovalRules(ask=[RemoteAction.SEARCH]),
            approver=lambda request: False,
        ),
        plugins=[
            MCP(
                "docs", transport=transport, tools=MCPTools(actions={"search": RemoteAction.SEARCH})
            )
        ],
    )
    result = await agent.run("search")
    assert result.tool_calls[0][1].status is ToolStatus.DENIED
    question = next(event for event in result.events if isinstance(event, ApprovalRequestedEvent))
    assert question.execution == ExternalExecution(server="docs", tool="search")
    assert transport.calls == []


@pytest.mark.parametrize(
    "options",
    [
        pytest.param({"tools": MCPTools(include=("missing",))}, id="included"),
        pytest.param({"tools": MCPTools(readonly=("missing",))}, id="readonly"),
        pytest.param({"tools": MCPTools(eager=("missing",))}, id="eager"),
    ],
)
async def test_missing_tools_fail_startup_and_release_connection(options):
    transport = MemoryTransport()
    model = ScriptedModel(["unused"])
    with pytest.raises(Exception, match="omitted configured tools"):
        await Agent(model=model, plugins=[MCP("docs", transport=transport, **options)]).run("x")
    assert model.requests == []
    assert transport.opened == transport.closed == 1


async def test_recipe_isolated_between_concurrent_sessions():
    transport = MemoryTransport()
    plugin = MCP("docs", transport=transport)
    first = Agent(model=ScriptedModel(["first"]), plugins=[plugin])
    second = Agent(model=ScriptedModel(["second"]), plugins=[plugin])
    async with first.session() as a, second.session() as b:
        assert transport.opened == 2 and transport.closed == 0
        assert own_tools(a.scope[ToolRegistry].definitions) == own_tools(
            b.scope[ToolRegistry].definitions
        )
    assert transport.closed == 2


async def test_call_timeout_and_abort_propagate_cancellation():
    transport = MemoryTransport(delay=30)
    result, _ = await run_tool(transport, timeouts=MCPTimeouts(call_seconds=0.02))
    assert result.tool_calls[0][1].status is ToolStatus.TIMEOUT
    assert len(transport.calls) == 1
    assert transport.cancelled.is_set()

    transport = MemoryTransport(delay=30)
    call = ToolCall("docs__search", {"query": "x"})
    agent = Agent(
        model=ScriptedModel([[ModelChunk(tool_call=call)]]),
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[MCP("docs", transport=transport)],
    )
    async with agent.session() as session:
        handle = await session.submit("search")
        await asyncio.wait_for(transport.started.wait(), 2)
        await session.abort()
        await handle.result()
        await asyncio.wait_for(transport.cancelled.wait(), 2)
    assert transport.closed == 1 and len(transport.calls) == 1


async def test_startup_timeout_drains_connection_task():
    closed = asyncio.Event()

    class SlowTransport(ClientTransport):
        def create(self):
            return self

        @asynccontextmanager
        async def connect_session(self, **session_kwargs):
            try:
                await asyncio.sleep(30)
                yield
            finally:
                closed.set()

    with pytest.raises(TimeoutError):
        await Agent(
            model=ScriptedModel(["unused"]),
            plugins=[
                MCP("slow", transport=SlowTransport(), timeouts=MCPTimeouts(startup_seconds=0.02))
            ],
        ).run("x")
    assert closed.is_set()


async def test_structured_and_image_content_and_output_limits():
    transport = MemoryTransport(
        result=CallToolResult(
            content=[
                TextContent(type="text", text="summary"),
                ImageContent(type="image", data="aA==", mime_type="image/png"),
            ],
            structured_content={"answer": 42},
        )
    )
    result, _ = await run_tool(transport)
    value = result.tool_calls[0][1]
    assert json.loads(value.content[-1].text) == {"answer": 42}
    assert value.content[1].asset.sha256 == hashlib.sha256(b"h").hexdigest()
    assert value.content[1].asset.media_type == "image/png"
    transport = MemoryTransport(
        result=CallToolResult(content=[TextContent(type="text", text="x" * 1000)])
    )
    call = ToolCall("docs__search", {"query": "x"})
    agent = Agent(
        model=ScriptedModel([[ModelChunk(tool_call=call)], "done"]),
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[MCP("docs", transport=transport)],
        context=Context(max_tool_output_chars=256),
    )
    result = await agent.run("x")
    assert result.tool_calls[0][1].truncation is not None


@pytest.mark.parametrize(
    "result",
    [
        CallToolResult(content=[TextContent(type="text", text="business failure")], is_error=True),
        CallToolResult(content=[AudioContent(type="audio", data="aA==", mime_type="audio/wav")]),
    ],
)
async def test_errors_and_unsupported_content_are_explicit(result):
    value, _ = await run_tool(MemoryTransport(result=result))
    assert value.tool_calls[0][1].status is ToolStatus.ERROR


async def test_reopening_session_does_not_replay_remote_calls(tmp_path):
    transport = MemoryTransport()
    call = ToolCall("docs__search", {"query": "once"})
    model = ScriptedModel([[ModelChunk(tool_call=call)], "done", "next"])
    agent = Agent(
        model=model,
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[MCP("docs", transport=transport)],
    )
    async with agent.session() as session:
        await session.run("search")
    async with agent.session() as session:
        await session.run("continue")
    assert transport.calls == [("search", {"query": "once"})]


async def test_real_stdio_transport(tmp_path):
    server = tmp_path / "server.py"
    server.write_text(
        """from fastmcp import FastMCP
mcp = FastMCP("stdio-test")
@mcp.tool()
def echo(query: str) -> str:
    return query
if __name__ == "__main__":
    mcp.run(transport="stdio")
""",
        encoding="utf-8",
    )
    call = ToolCall("local__echo", {"query": "stdio works"})
    agent = Agent(
        model=ScriptedModel([[ModelChunk(tool_call=call)], "done"]),
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[
            MCP.stdio(
                "local",
                command=sys.executable,
                args=[str(server)],
                timeouts=MCPTimeouts(startup_seconds=15),
            )
        ],
    )
    result = await agent.run("echo")
    assert result.tool_calls[0][1].text.splitlines()[0] == "stdio works"


async def test_stdio_environment_cwd_and_literal_arguments(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_MCP_TEST_SECRET", "must not be inherited")
    server = tmp_path / "server.py"
    server.write_text(
        """import os
import sys
from fastmcp import FastMCP
server = FastMCP("process-settings")
@server.tool()
def inspect() -> dict[str, object]:
    return {
        "secret": os.environ.get("HARNESS_MCP_TEST_SECRET"),
        "mode": os.environ.get("HARNESS_MCP_TEST_MODE"),
        "args": sys.argv[1:],
        "cwd": os.getcwd(),
    }
if __name__ == "__main__":
    server.run(transport="stdio")
""",
        encoding="utf-8",
    )
    argument = 'literal "quote"; $(not-a-command) & > file'
    async with Agent(model=ScriptedModel(["unused"])).session() as session:
        await session.mount(
            MCP.stdio(
                "local",
                command=sys.executable,
                args=[str(server), argument],
                cwd=tmp_path,
                env={"HARNESS_MCP_TEST_MODE": "explicit"},
                timeouts=MCPTimeouts(startup_seconds=15),
            )
        )
        result = await session.scope[ToolRegistry].execute(ToolCall("local__inspect", {}))
    assert not result.is_error
    value = json.loads(result.content[-1].text)
    assert value == {"secret": None, "mode": "explicit", "args": [argument], "cwd": str(tmp_path)}


@pytest.mark.parametrize("failure", ["exit", "malformed"])
async def test_stdio_failure_hides_tools_without_retry(tmp_path, failure):
    server = tmp_path / "server.py"
    server.write_text(
        """import asyncio
import os
import sys
from mcp.server import MCPServer
server = MCPServer("broken-process")
protocol_stdout = os.dup(sys.stdout.fileno())
@server.tool()
async def fail() -> str:
    if sys.argv[1] == "exit":
        os._exit(7)
    os.write(protocol_stdout, b"invalid JSON" + bytes([10]))
    await asyncio.sleep(60)
    return "unreachable"
if __name__ == "__main__":
    server.run(transport="stdio")
""",
        encoding="utf-8",
    )
    async with Agent(model=ScriptedModel(["unused"])).session() as session:
        await session.mount(
            MCP.stdio(
                "local",
                command=sys.executable,
                args=[str(server), failure],
                timeouts=MCPTimeouts(startup_seconds=15),
            )
        )
        registry = session.scope[ToolRegistry]
        async with asyncio.timeout(5):
            result = await registry.execute(ToolCall("local__fail", {}))
        assert result.status is ToolStatus.ERROR
        assert own_tools(registry.definitions) == ()
        assert (await registry.execute(ToolCall("local__fail", {}))).is_error


async def test_business_error_does_not_close_the_connection():
    transport = MemoryTransport(
        result=CallToolResult(content=[TextContent(type="text", text="not found")], is_error=True)
    )
    async with Agent(model=ScriptedModel(["unused"])).session() as session:
        await session.mount(MCP("docs", transport=transport))
        registry = session.scope[ToolRegistry]
        first = await registry.execute(ToolCall("docs__search", {"query": "missing"}))
        assert first.status is ToolStatus.ERROR and own_tools(registry.definitions)
        transport.result = CallToolResult(content=[TextContent(type="text", text="found")])
        assert (
            await registry.execute(ToolCall("docs__search", {"query": "exists"}))
        ).text == "found"
    assert len(transport.calls) == 2 and transport.closed == 1


async def test_idle_disconnect_hides_tools_on_the_next_call():
    transport = MemoryTransport()
    async with Agent(model=ScriptedModel(["unused"])).session() as session:
        await session.mount(MCP("docs", transport=transport))
        await transport.server_output.aclose()
        await asyncio.wait_for(transport.server_stopped.wait(), 2)
        registry = session.scope[ToolRegistry]
        result = await registry.execute(ToolCall("docs__search", {"query": "disconnected"}))
        assert result.status is ToolStatus.ERROR
        assert own_tools(registry.definitions) == ()
    assert transport.calls == [] and transport.closed == 1


async def test_repeated_catalog_cursor_fails_startup_and_closes_connection():
    transport = MemoryTransport(page_size=0)
    model = ScriptedModel(["unused"])
    with pytest.raises(ValueError, match="repeated a pagination cursor"):
        await Agent(model=model, plugins=[MCP("docs", transport=transport)]).run("x")
    assert transport.closed == 1 and model.requests == []


async def test_http_transport_with_real_mcp_server_and_auth(monkeypatch):
    server = MCPServer("http-test")

    @server.tool()
    def echo(query: str) -> str:
        return query

    app = server.streamable_http_app(stateless_http=True, json_response=True)
    clients = []
    requests = []
    client_type = httpx2.AsyncClient

    async def record(request):
        requests.append(request)

    def create_client(**kwargs):
        kwargs.setdefault("event_hooks", {}).setdefault("request", []).append(record)
        client = client_type(
            **kwargs,
            transport=httpx2.ASGITransport(app=app),
        )
        clients.append(client)
        return client

    monkeypatch.setattr(mcp_transport.httpx2, "AsyncClient", create_client)
    call = ToolCall("web__echo", {"query": "http works"})
    agent = Agent(
        model=ScriptedModel([[ModelChunk(tool_call=call)], "done"]),
        plugins=[
            MCP.http(
                "web",
                url="http://127.0.0.1:8000/mcp",
                headers={"X-Project": "docs"},
                auth=httpx2.BasicAuth("user", "password"),
                tools=MCPTools(readonly=("echo",)),
            ),
        ],
    )
    async with app.router.lifespan_context(app):
        result = await agent.run("echo")
    assert result.tool_calls[0][1].text.splitlines()[0] == "http works"
    assert clients and all(client.is_closed for client in clients)
    assert requests and all(request.headers["X-Project"] == "docs" for request in requests)
    assert all(request.headers["Authorization"].startswith("Basic ") for request in requests)


@pytest.mark.parametrize(
    "tools",
    [
        pytest.param(
            [
                Tool(name="a.b", input_schema={"type": "object"}),
                Tool(name="a_b", input_schema={"type": "object"}),
            ],
            id="names-collide-after-normalization",
        ),
        pytest.param(
            [
                Tool(name="same", input_schema={"type": "object"}),
                Tool(name="same", input_schema={"type": "object"}),
            ],
            id="duplicate-names",
        ),
        pytest.param(
            [Tool(name="invalid", input_schema={"type": "not-a-json-type"})], id="invalid-json-type"
        ),
        pytest.param(
            [
                Tool(
                    name="invalid",
                    input_schema={"type": "object", "$schema": "https://invalid.example/schema"},
                )
            ],
            id="unknown-schema-dialect",
        ),
    ],
)
async def test_invalid_catalogs_fail_atomically(tools):
    transport = MemoryTransport(tools)
    model = ScriptedModel(["unused"])
    with pytest.raises((ValueError, ToolNameConflict, SchemaError, MCPError)):
        await Agent(model=model, plugins=[MCP("docs", transport=transport)]).run("x")
    assert transport.closed == 1 and model.requests == []


async def test_long_names_are_stable_and_provider_safe():
    transport = MemoryTransport([Tool(name="long." * 25, input_schema={"type": "object"})])
    recipe = MCP("docs", transport=transport)
    agent = Agent(model=ScriptedModel(["unused"]), plugins=[recipe])
    async with agent.session() as session:
        first = session.scope[ToolRegistry].definitions[0].name
    async with agent.session() as session:
        second = session.scope[ToolRegistry].definitions[0].name
    assert first == second and len(first) == 64
    assert set(first) <= set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")


@pytest.mark.parametrize(
    "schema,arguments,success",
    [
        (
            {
                "type": "object",
                "properties": {"query": {"$ref": "#/$defs/query"}},
                "$defs": {"query": {"type": "string"}},
            },
            {"query": "local"},
            True,
        ),
        (
            {"type": "object", "properties": {"query": {"$ref": "https://invalid.example/schema"}}},
            {"query": "remote"},
            False,
        ),
    ],
)
async def test_schema_references_are_local_only(schema, arguments, success):
    transport = MemoryTransport([Tool(name="search", input_schema=schema)])
    result, _ = await run_tool(transport, arguments)
    assert (not result.tool_calls[0][1].is_error) is success
    assert bool(transport.calls) is success


@pytest.mark.parametrize(
    "output",
    [
        None,
        pytest.param({"answer": "wrong"}, id="wrong-type"),
        pytest.param({"answer": 42}, id="matching-output"),
    ],
)
async def test_output_contract_is_validated(output):
    transport = MemoryTransport(
        [
            Tool(
                name="search",
                input_schema=SCHEMA,
                output_schema={
                    "type": "object",
                    "properties": {"answer": {"type": "integer"}},
                    "required": ["answer"],
                },
            )
        ],
        result=CallToolResult(
            content=[TextContent(type="text", text="summary")], structured_content=output
        ),
    )
    result, _ = await run_tool(transport)
    assert result.tool_calls[0][1].is_error is (output != {"answer": 42})


@pytest.mark.parametrize(
    "options",
    [
        pytest.param(lambda: {"tools": MCPTools(include="search")}, id="text-include-tools"),
        pytest.param(lambda: {"tools": MCPTools(readonly="search")}, id="text-readonly-tools"),
        pytest.param(
            lambda: {"timeouts": MCPTimeouts(startup_seconds=0)}, id="zero-startup-timeout"
        ),
        pytest.param(
            lambda: {"timeouts": MCPTimeouts(call_seconds=float("inf"))},
            id="infinite-call-timeout",
        ),
    ],
)
def test_invalid_configuration_does_not_open_a_connection(options):
    transport = MemoryTransport()
    with pytest.raises((ValueError, TypeError)):
        MCP("docs", transport=transport, **options())
    assert transport.opened == 0


def test_mcp_recipe_construction_needs_no_runtime_services():
    code = """
import sys

def guard(event, args):
    if event in {"socket.connect", "socket.bind", "subprocess.Popen"}:
        raise AssertionError(f"Unexpected I/O during recipe construction: {event}")

sys.addaudithook(guard)
from harnessed.plugins.mcp import MCP, MCPTimeouts, MCPTools

read = MCPTools(tool_search_description='Read')
http = MCP.http('docs', url='https://example.com/mcp', skills=True, tools=read)
stdio = MCP.stdio('local', command='unavailable-server', tools=MCPTools(tool_search_description='Edit'))
assert http.config.skills and http.config.tool_search_description == 'Read'
assert stdio.config.server_name == 'local' and stdio.config.tool_search_description == 'Edit'
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr


def test_optional_import_isolation():
    code = """
import importlib.abc
import sys
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, *args):
        if fullname.split('.')[0] in {'fastmcp', 'mcp', 'jsonschema'}:
            raise ImportError('blocked optional dependency')
sys.meta_path.insert(0, Block())
import harnessed
import harnessed.plugins
from harnessed.kernel import Scope
assert not any(name == 'mcp' or name.startswith('mcp.') for name in sys.modules)
assert not any(name == 'fastmcp' or name.startswith('fastmcp.') for name in sys.modules)
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr


async def test_multi_round_result_does_not_repeat_an_approved_call() -> None:
    transport = MemoryTransport(result=InputRequiredResult(request_state="continue"))
    result, _ = await run_tool(transport)
    assert result.tool_calls[0][1].status is ToolStatus.ERROR
    assert transport.calls == [("search", {"query": "hello"})]
    assert transport.closed == 1


async def test_malformed_stdio_startup_fails_before_startup_timeout(tmp_path: Path) -> None:
    server = tmp_path / "malformed_server.py"
    server.write_text(
        "import time\nprint('invalid JSON', flush=True)\ntime.sleep(60)\n", encoding="utf-8"
    )
    model = ScriptedModel(["unused"])
    async with asyncio.timeout(5):
        with pytest.raises(ToolError, match="MCP connection closed"):
            await Agent(
                model=model,
                plugins=[
                    MCP.stdio(
                        "broken",
                        command=sys.executable,
                        args=[str(server)],
                        timeouts=MCPTimeouts(startup_seconds=15),
                    )
                ],
            ).run("x")
    assert model.requests == []
