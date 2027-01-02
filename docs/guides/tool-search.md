# Tool search

By default, the model sees the full schemas of all available tools. Add
`ToolSearch()` once to let the model discover your plugin and MCP tools on
demand. This choice applies at every catalog size.

```python
from harnessed import Agent, Plugin, tool
from harnessed.plugins import ToolSearch


class Weather(Plugin):
    @tool(description="Forecast the weather for a location.")
    async def weather_forecast(self, latitude: float, longitude: float) -> str: ...


agent = Agent(model=model, plugins=[Weather(), ToolSearch()])
```

The model calls `search_tools` with a list of queries. It receives matching
names and descriptions and can call those tools from the next step on.
A query that is the exact name of a deferred tool, such as `weather_forecast`,
loads only that tool. Other queries are
[ranked by keyword](#replacing-the-search). One call can mix both.

When there is nothing to discover, Harnessed omits the search tool from an
ordinary model request.

## Before the first search

On Anthropic and providers without native tool search, Harnessed adds a
compact directory to the description of `search_tools`. The weather example
produces this entry

```text
- Weather (1 tool)
  weather_forecast — "Forecast the weather for a location."
```

OpenAI Responses models with native tool search already show the names and
descriptions of individual deferred functions. Harnessed uses those hints
and skips the directory. Responses models without native support use the
same directory as other fallback providers.

To describe when a group of tools is useful, set the optional
`tool_search_description` class attribute on the plugin.

```python
class Calendar(Plugin):
    tool_search_description = "Check availability and find appointments."

    @tool(description="List calendar events in a time range.")
    async def list_events(self, start: str, end: str) -> str: ...
```

The directory shows the summary once alongside the tool names.

```text
- Calendar (1 tool) — "Check availability and find appointments."
  list_events
```

For a German assistant, you can write the summary in the user's language,
for example `"Im Kalender Termine und freie Zeiten prüfen."`. The model can
then connect “Habe ich morgen Nachmittag noch was frei?” to the search term
`list_events`. The summary only guides discovery. The search still ranks
the original tool definitions, so keep a useful `description` on each tool.
For MCP, pass `tools=MCPTools(tool_search_description=...)` to
`MCP`, `MCP.http` or `MCP.stdio` to describe a server's selected tools.

Only deferred tools present after session and request filtering contribute
entries. Harnessed treats catalog text as data and shortens descriptions to
one line. The directory uses at most 4,096 UTF-8 bytes, including its
instructions. Smaller sources get detail first. Larger sources can shrink
to names or a tool count, with a final count for any remaining sources.
This limit only affects the listing. Every eligible tool stays searchable,
and revealing a tool leaves the directory unchanged.

## Choosing eager tools

Each search costs a model step. Keep tools used in most conversations
eager. For example, a weather assistant can call the forecast immediately
while discovering calendar tools on demand.

```python
agent = Agent(
    model=model,
    plugins=[Weather(), Calendar(), ToolSearch(eager=[Weather.weather_forecast])],
)
```

`eager` accepts the same [typed selectors](tools.md#select-tools-without-repeating-names)
as approvals. Use a method on a class for all its instances, a bound method
for one plugin recipe or an action enum member for tools sharing that action.

A plugin author keeps a tool eager in every application with `@tool(eager=True)`.

| Declaration | Without `ToolSearch()` | With `ToolSearch()` |
| --- | --- | --- |
| `@tool`, `ToolSpec()` or `MCP(...)` | Eager | Deferred |
| `@tool(eager=True)` or `ToolSpec(eager=True)` | Eager | Eager |
| `MCPTools(eager=True)` or named in `MCPTools(eager=(...))` | Eager | Eager |
| Selected by `ToolSearch(eager=[...])` | Eager | Eager |

Filesystem, shell, skill loading, subagent control, child status replies and
reading stored tool output declare `eager=True`. Diagnostic tools from
`Introspection` follow the ordinary plugin default. For MCP,
`MCPTools(eager=True)` keeps every selected tool of a server eager and
`MCPTools(eager=("search",))` keeps the named ones.

Inspect `session.tools["weather_forecast"].deferred` to see the session's
effective setting. It follows mounts and unmounts. A request that
[requires a particular tool](tools.md#require-a-tool-for-the-next-step)
gets that tool's full schema for that request. A successful search reveals
the schema without changing the session setting.

Deferral only controls schema visibility. A model that calls an unrevealed
tool still goes through the usual conditions, approvals and hooks.

## Why the prompt cache survives

`tools` is the first section of a model request, so changing it in the middle of
a conversation invalidates the cached prefix for everything after it. Hiding a
tool by filtering `ModelRequest.tools` in a `PrepareRequest` hook does exactly
that. A [`when` condition](tools.md#conditional-tools) holds for the whole
activation, so it keeps the catalog stable; it answers a different question:
whether this activation offers the tool at all.

Tool search instead keeps the declaration of the tools fixed and records each
discovery in the history:

- Deferred tools are in `tools` from the first request, marked with the
  provider's deferral flag. The provider knows them, the model does not see
  their schemas yet.
- The `search_tools` result names the tools it found. The adapter sends it as
  the provider's reveal: `tool_reference` blocks on Anthropic and a
  `tool_search_output` item on OpenAI Responses. The prefix before it does not
  change.
- Which tools are revealed follows from those results in the request's messages,
  not from mutable state. A reopened session reveals the same tools.

Providers without native tool search receive a revealed tool as an ordinary
`tools` entry. That costs one cache miss per discovery, and the list stays the
same until the next one.

## Replacing the search

The default search ranks each query on its own with BM25 over the deferred
tools' names, descriptions and parameter names and descriptions. A word in the
name weighs more than one in the description, and a word most tools share weighs
less than a rare one.

Names are split at underscores and camelCase, common English plurals match their
singular, and function words such as "the" are ignored. Matches far below a
query's best one are left out, so a word shared by chance does not fill the
result.

The per-query rankings are interleaved, so every query contributes its best match
before any query its second best. Tools that are not revealed yet come before
revealed ones, and at most `max_results=5` names are returned. Tools requested
by their exact name skip the ranking and do not count towards this limit.

The ranking is lexical: it finds `weather_forecast` for "forecast" but not for
"will it rain". Pass `search=` to use your own ranking, for example embeddings:

```python
from collections.abc import Sequence

from harnessed.models import ToolDefinition


async def rank(queries: Sequence[str], tools: Sequence[ToolDefinition]) -> list[str]:
    """Return the names of the matching tools, most relevant first."""
    ...


ToolSearch(search=rank, max_results=10)
```

The function receives the queries that are not exact tool names and the deferred
definitions visible to the session. It may be synchronous or asynchronous; a
synchronous function runs on the event loop. Names that are not deferred tools of the session are ignored,
and at most `max_results` of its names are revealed. It is not called when every
query is an exact tool name.

`search_tools` is an ordinary readonly tool in the registry, so hooks, approvals,
events and tracing see its calls like any other.

## Lifetime of a reveal

A revealed tool stays revealed. There is no way to hide it again, because no
provider can withdraw a tool without invalidating the cache.

Compaction resets the reveals it summarizes. The summary replaces the search
results, so the tools found there are deferred again and the model searches
anew when it needs them. Search results kept after compaction keep their tools
revealed.

## Inspecting reveals

`ToolResult.revealed_tools` and `ToolMessage.revealed_tools` carry the names one
search result revealed. `ModelRequest.revealed_tools` lists the tools revealed in
a request, in the order of their first reveal, and `ModelRequest.tool_search`
returns the search definition when the request defers any tool. A custom
`Model` implementation reads `ToolDefinition.deferred`, `ToolDefinition.kind`
and these fields to build its provider's representation.

Set `ModelInfo(name, provides_tool_search_hints=True)` on a custom model only
if its provider already shows deferred tool names and descriptions before
the first search. The default is `False`.

When a stored tool message omits `revealed_tools`, it reveals no tools.
