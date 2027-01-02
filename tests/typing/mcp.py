from typing import assert_type

from harnessed import Plugin
from harnessed.plugins.mcp import MCP, MCPTimeouts, MCPTools, MCPTransport


def configure(transport: MCPTransport) -> list[MCP]:
    http = MCP.http(
        "docs",
        url="https://example.com/mcp",
        tools=MCPTools(
            include=("search",), eager=("search",), tool_search_description="Find documentation."
        ),
    )
    stdio = MCP.stdio(
        "local", command="python", args=["server.py"], tools=MCPTools(readonly=("read",))
    )
    custom = MCP("test", transport=transport, timeouts=MCPTimeouts(call_seconds=30))
    assert_type(http, MCP)
    assert_type(http.config.tool_search_description, str | None)
    assert_type(stdio, MCP)
    assert_type(custom, MCP)
    return [http, stdio, custom]


class CustomMCP(MCP):
    pass


class ProjectDocs(Plugin):
    def mcp_servers(self) -> tuple[MCP, ...]:
        return (MCP.http("docs", url="https://example.com/mcp"),)


assert_type(CustomMCP.http("custom", url="https://example.com/mcp"), CustomMCP)
