# Consume MCP server tools and skills

Install `harnessed[mcp]` and import `MCP` from `harnessed.plugins.mcp`. The
optional integration uses FastMCP 4 (`fastmcp-slim[client]`) with MCP SDK 2 and
its native client transports to consume existing MCP servers. The MCP extra also
installs `fastmcp-tasks` for the modern tasks extension. That package includes
FastMCP server dependencies.

Importing the integration enables the upstream task extension for FastMCP
clients constructed later in the same process. Consuming tasks requires no local
worker or Redis service. Harnessed does not host MCP servers or publish local
tools over MCP.

Local Python tools use Harnessed's own `@tool` decorator and remain inside the
agent runtime. Each plugin recipe describes one server. Opening a session
connects it, discovers its tools and registers them on the normal Harnessed
execution pipeline. Closing the mount releases its tools, client and any
subprocess it launched.

## Connect to a server

```python
from harnessed import Agent
from harnessed.plugins.mcp import MCP, MCPTools

docs = MCP.http(
    "docs",
    url="https://docs.example.com/mcp",
    tools=MCPTools(
        include=("search", "read_document"),
        readonly=("search", "read_document"),
    ),
)

agent = Agent(model="openai:gpt-5.4", plugins=[docs])
```

`http()` uses Streamable HTTP. It accepts `headers=` and FastMCP's `auth=` options:
a bearer-token string, `"oauth"` for its interactive OAuth helper, or an `httpx2.Auth`
object such as a configured `fastmcp.client.auth.OAuth` or MCP `OAuthClientProvider`.
Configure token storage and interactive authorization callbacks in the application.
Return `mcp.shared.auth.AuthorizationCodeResult` with `code`, `state` and
the optional authorization-response `iss`. Each mount owns its HTTP client.
The client negotiates the protocol with the server and sends a bounded
DELETE request on close for stateful sessions.

For machine-to-machine OAuth, bind pre-registered credentials to the
authorization server with `issuer=`.

```python
from fastmcp.client.auth import ClientCredentialsOAuthProvider

auth = ClientCredentialsOAuthProvider(
    client_id="docs-client",
    client_secret="application-provided-secret",
    issuer="https://auth.example.com",
)
docs = MCP.http("docs", url="https://docs.example.com/mcp", auth=auth)
```

Set `issuer=` on `PrivateKeyJWTOAuthProvider` as well. Clear unbound registrations
and register again, or bind a pre-registered record to its issuer.
If credentials may already have reached an untrusted server, rotate client secrets
and revoke the associated tokens.

Connect to an installed stdio MCP server using its command and argument vector:

```python
import sys
from harnessed.plugins.mcp import MCP

project = MCP.stdio(
    "project",
    command=sys.executable,
    args=("tools_server.py",),
    cwd="/path/to/project",
    env={"PROJECT_MODE": "development"},
)
```

`stdio()` delegates process startup and shutdown to FastMCP's `StdioTransport`,
with `keep_alive=False` so each mount releases its owned subprocess. Its
`env` supplements the SDK's minimal inherited environment, rather than copying
the application's entire environment. It never joins arguments into a shell
command. Server stderr goes to the application's stderr.

Construction performs no I/O. Add several recipes to `plugins=[...]` to connect
several servers. Recipes can be reused across concurrent sessions; each mount
gets a separate connection and catalog.

## Bring servers with a plugin

Override `mcp_servers()` when a server's tools belong with a plugin's skills,
instructions or Python tools. The synchronous method returns configured MCP
recipes. Each activation connects to the servers after the plugin's own setup.

```python
from typing import override

from harnessed import Agent, Plugin, PluginConfig
from harnessed.plugins.mcp import MCP, MCPTools


class DocsConfig(PluginConfig):
    url: str


class Docs(Plugin[DocsConfig]):
    @override
    def mcp_servers(self) -> tuple[MCP, ...]:
        return (MCP.http("docs", url=self.config.url, tools=MCPTools(include=("search",))),)


docs = Docs(config=DocsConfig(url="http://localhost:8000/mcp"))
agent = Agent(model="openai:gpt-5.4", plugins=[docs])
```

The agent can call `docs__search` while `Docs` is active. Closing its mount
removes the tools and closes its connections. If any server fails to start,
the activation rolls back all servers it already connected. Each recipe accepts
the same filters, approvals-related action keys and timeouts as a standalone
MCP plugin.

## Names, selection and approvals

The model sees separate tools with the server's descriptions and JSON Schemas.
Server `docs` and remote tool `search` become `docs__search`. Server names use
ASCII letters, digits, underscores and hyphens, start with a letter or digit,
and have at most 32 characters. Remote punctuation is replaced with underscores;
names exceeding 64 characters use a deterministic hash suffix. Collisions fail
startup instead of replacing another tool.

`tools=MCPTools(...)` configures how the server's tools are registered.
`include=None` exposes every discovered tool; `include=()` exposes
none. Filters and `readonly` use the original remote names. A configured
name missing from the complete paginated catalog fails startup before a model
request. Schemas are checked at mount time; arguments are validated without
coercion before network execution. Schema references never trigger downloads.

Server annotations and `readonly` describe tool behavior. List only tools
without side effects there: a readonly call that a
[crash interrupted](sessions.md#resume-after-a-crash) runs again on `resume()`.
The application sets its policy on the agent. Bind a remote name at the client boundary with
`MCPTools(actions={"search": DocumentAction.SEARCH})` and refer to the enum in
`Approvals(rules=ApprovalRules(ask=[DocumentAction.SEARCH]))`. An omitted policy permits remote tools.
See [approvals](approvals.md).

`parallel=False` is the default; enable parallel execution explicitly when the server supports it.
With [`ToolSearch()`](tool-search.md), the model discovers each selected MCP
tool on demand. Set `deferred=False` to keep the whole server direct, or pass
one of its configured action enum members to `ToolSearch(direct=[...])`.
Pass `search_description="Find documents."`
to summarize the server in the [search directory](tool-search.md#before-the-first-search).
The summary applies only to discovery and is independent of `server_instructions`.
Runtime tool events, tracing, output limits and spill use the existing pipeline.

## Lifetimes and failures

`timeouts=MCPTimeouts(...)` sets the deadlines.
`startup_seconds=10.0` bounds connection, initialization and catalog discovery.
`call_seconds=60.0` bounds a foreground call, including input rounds.
Once the server accepts a background task, `task_seconds=600.0` bounds
the wait for its result.
All timeouts must be finite positive numbers. Failed startup unwinds acquired resources.

Timeout or cancellation closes that mount's connection and hides its tools.
This also interrupts other calls using that connection when `parallel=True`.
Harnessed closes its owned transport so all calls sharing the failed mount
observe the same unavailable connection.
Remote cancellation is best-effort because an external operation may already have
completed. Transport failures never trigger a retry.

Protocol errors, including a terminated HTTP session or a crashed stdio server,
also close the connection when a call detects the failure. A tool's ordinary
`isError` result leaves the connection available. The built-in transports reject
malformed messages immediately instead of waiting for a call timeout. HTTP session
termination uses a five-second network inactivity timeout, so an unresponsive
DELETE endpoint does not indefinitely hold up mount cleanup.

The tool catalog is a snapshot for the mount's lifetime. To reconnect or discover
changed tools, remove and mount a new recipe:

```python
async with agent.session() as session:
    handle = await session.mount(project)
    result = await session.run("Inspect the project.")
    await handle.aclose()
```

A prepared call retains its registration identity. Removing or replacing the
plugin prevents that call from silently using a replacement server. Reopening
a stored session makes a fresh connection. When a turn resumes, Harnessed
reuses recorded results without repeating completed remote operations.

## Server skills and instructions

Enable `skills=True` on a recipe to negotiate the MCP skills extension. A server
that omits it fails startup. Discovered names appear in a separate section of
the session prompt after connecting. They keep the names in their frontmatter.
A collision with another skill fails the mount with `PluginConflict`.

```python
docs = MCP.http("docs", url="https://docs.example.com/mcp", skills=True, server_instructions=True)
```

`load_skill` reads the instruction body on demand. For a static manifest it also
lists relative filenames. Each resource read verifies the advertised size and
SHA-256 digest, including the read of `SKILL.md`. A dynamic skill lists no files.
The model can use `read_skill_file` with a relative path from its instructions.
Loaded instructions participate in the same compaction and restoration as local
skills.

Set `server_instructions=True` to append the server's own instructions when
present. Both options default to false and work on recipes returned by
`mcp_servers()`. Closing the mount removes its catalog and prompt sections.

## Background tasks and input requests

On a modern connection, a server can return a task for an ordinary tool call.
Harnessed polls using the advertised interval, emits status messages as tool
progress, and records the terminal result under the original tool call.
Aborting or timing out after receipt of the task ID requests cancellation on
the server. Reopening recorded history does not resubmit the task.

Applications can enable individual kinds of MCP input with `MCPInputHandlers`.
For example, provide a roots callback that discloses a specific workspace:

```python
from harnessed.plugins.mcp import MCP, MCPInputHandlers

handlers = MCPInputHandlers(roots=lambda _context: ["file:///srv/docs"], max_rounds=3)
docs = MCP.http("docs", url="https://docs.example.com/mcp", input_handlers=handlers)
```

`elicitation=`, `sampling=` and `roots=` accept the corresponding FastMCP client
callbacks. Sampling runs only when the application supplies a handler. Choose
which model it may use, what content it may receive, and its spending limit.
With handlers, the default limit is five input rounds. Without handlers a tool
returning `InputRequiredResult` fails immediately. Each continuation carries
the server's opaque request state and stays within the approved tool execution.

## Results and extension points

Text and images map to the existing Harnessed content parts. `structuredContent`
is preserved as a JSON text part alongside any textual summary, and checked
against the tool's declared output schema. `isError` becomes an error result;
protocol failures use the normal tool error formatter. Unsupported audio,
resource links and embedded resource blocks fail explicitly. Resource reads are
scoped to opted-in skills.

## Deployment boundary

Configure server endpoints, commands and trusted read-only tools in application
code. A stdio server runs with the application's OS permissions; its minimal
inherited environment is not a sandbox. Use process or container isolation for
servers that need restricted access to files, credentials or the network.

Use HTTPS and scoped authentication for remote production servers. If endpoints
or OAuth discovery URLs can come from outside the application, enforce outbound
network policy to prevent access to unintended internal services. The SDK rejects
cross-origin MCP redirects rather than forwarding credentials to another origin.

Treat tool descriptions, results, skill files and server instructions as untrusted
model input. Enable prompt contributions only for servers you choose to trust. Schema validation
and approval policies enforce call contracts and permissions; they do not make
server-provided text safe instructions. The normal output limit bounds retained
result text, not transport bytes, image data or JSON Schema validation CPU time.
Apply resource limits at the process or deployment boundary when connecting to
untrusted servers.

## Custom transports

For other FastMCP transports, construct `MCP(name, transport=recipe)`. The exported
`MCPTransport` protocol requires `create() -> fastmcp.client.transports.ClientTransport`.
Each call must return a fresh transport: FastMCP transports can carry mutable
connection state and must not be shared between mounts. FastMCP owns initialization
and the session task; Harnessed owns the mount, availability and cleanup.

```python
from fastmcp.client.transports import ClientTransport, StreamableHttpTransport


class DocsTransport:
    def create(self) -> ClientTransport:
        return StreamableHttpTransport("https://docs.example.com/mcp")


docs = MCP("docs", transport=DocsTransport())
```

Run `uv run --extra mcp python -m examples.applications.09_mcp --url http://localhost:8000/mcp`
to consume an existing read-only `search(query: str)` tool with a scripted model.
The example requires an externally supplied MCP endpoint. See the upstream
[FastMCP client](https://gofastmcp.com/clients/client) and
[transport documentation](https://gofastmcp.com/clients/transports) for the native
transport and authentication APIs.
