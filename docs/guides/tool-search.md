# Tool search

Every tool an agent can call is normally sent to the model with its full schema
on every request. With a few dozen tools that is fine. With several MCP servers
the definitions take a growing share of the context, and the model chooses worse
among many similar tools.

Tool search makes a deferred schema visible to the model after a matching
search. With native provider support, this keeps the request's tool list stable
for prompt caching. Mark tools that may wait as deferred and add `ToolSearch`:

```python
from harnessed import Agent, Plugin, tool
from harnessed.plugins import ToolSearch


class Weather(Plugin):
    @tool(deferred=True)
    async def weather_forecast(self, latitude: float, longitude: float) -> str:
        """Forecast the weather for a location."""
        ...


agent = Agent(model=model, plugins=[Weather(), ToolSearch()])
```

The model sees an ordinary `search_tools` tool. It calls it with a list of
queries and receives the matching tool names with their descriptions. From the
next step on it can call those tools.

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

## Deferring tools

`@tool(deferred=True)` and `ToolSpec(deferred=True)` mark one tool.
`MCP(..., deferred=True)`, `MCP.http(..., deferred=True)` and
`MCP.stdio(..., deferred=True)` mark every tool of a server, which suits large
catalogs.

`deferred` only decides whether the schema is shown up front. It does not change
whether the tool may run: `when`, approvals and hooks apply as before. A model
that calls a deferred tool it has not searched for runs it normally.

Without `ToolSearch` in the session, deferred tools are sent in full like any
other tool, so marking a tool never makes it unreachable.

Keep the few tools an agent uses in most conversations undeferred. Each search
costs the model a step, and a tool it needs anyway is cheaper to declare up
front. Deferral pays off for large catalogs of tools that any one conversation
needs only some of. Clear names and descriptions matter more than usual: they are
all the search can match on.

## Replacing the search

The default search ranks each query on its own with BM25 over the deferred tools'
names, descriptions and parameter names and descriptions. A word in the name
weighs more than one in the description, and a word most tools share weighs less
than a rare one. Names are split at underscores and camelCase, common English
plurals match their singular, and function words such as "the" are ignored.
Matches far below a query's best one are left out, so a word shared by chance
does not fill the result.

The per-query rankings are interleaved, so every query contributes its best match
before any query its second best. Tools that are not revealed yet come before
revealed ones, and at most `max_results=5` names are returned.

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

The function receives the queries and the deferred definitions visible to the
session. It may be synchronous or asynchronous; a synchronous function runs on
the event loop. Names that are not deferred tools of the session are ignored,
and at most `max_results` names are revealed.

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

Stored sessions written before this field existed read with an empty
`revealed_tools`.
