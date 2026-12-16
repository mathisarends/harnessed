import inspect
from collections.abc import Awaitable, Callable, Sequence
from typing import Annotated

from pydantic import Field

from harnessed.kernel import needs
from harnessed.models import ModelRequest, ToolDefinition, ToolKind, ToolResult
from harnessed.plugin import Plugin, PluginConfig
from harnessed.sessions import SessionContext
from harnessed.tools import ToolError, ToolSpec
from harnessed.tools.decorator import declare_tool

from .ranking import rank_tools

type ToolSearchFunction = Callable[
    [Sequence[str], Sequence[ToolDefinition]], Sequence[str] | Awaitable[Sequence[str]]
]

type SearchQueries = Annotated[
    list[str],
    Field(
        min_length=1,
        description=(
            "Words likely to appear in the names, descriptions or parameters of the tools "
            "you need, such as 'weather forecast'. "
            "Each query is matched on its own and the matches are combined."
        ),
    ),
]

_SEARCH_TOOL = "search_tools"


class ToolSearchConfig(PluginConfig):
    max_results: Annotated[int, Field(ge=1)] = 5


class ToolSearch(Plugin[ToolSearchConfig], slot="tool_search"):
    """Let the model find deferred tools and reveal them through the conversation.

    Tools declared with ``deferred=True`` stay in the model's tool list without
    their schemas. ``search_tools`` searches them and records the matches on its
    result, which reveals them from the next step on without changing the tool
    declarations already sent. A revealed tool stays revealed until compaction
    summarizes the search result.

    The default search ranks each query with BM25 over the tools' names,
    descriptions and parameter names, and interleaves the per-query rankings.
    ``search`` replaces it. It receives the queries and the deferred definitions
    and returns the names of the matching tools, most relevant first. A
    synchronous function runs on the event loop; names that are not deferred tools
    of the session are ignored. Either way, tools that are not revealed yet come
    before revealed ones within the ``max_results`` limit.
    """

    context = needs(SessionContext)

    def __init__(self, *, search: ToolSearchFunction | None = None, max_results: int = 5) -> None:
        super().__init__(config=ToolSearchConfig(max_results=max_results))
        self.search = search if search is not None else rank_tools

    @declare_tool(
        ToolSpec(
            name=_SEARCH_TOOL,
            readonly=True,
            parallel=True,
            kind=ToolKind.TOOL_SEARCH,
            description=(
                "Find tools that are available but not loaded yet.\n\n"
                "Search when none of your current tools fits the task. The tools found "
                "can be called from the next step on. If nothing is found, do not search "
                "again for the same thing."
            ),
        )
    )
    async def search_tools(self, queries: SearchQueries) -> ToolResult:
        if not any(query.strip() for query in queries):
            raise ToolError("Provide at least one non-empty search query")
        tools = tuple(self.context.tools.values())
        corpus = {tool.name: tool for tool in tools if tool.deferred}
        result = self.search(queries, tuple(corpus.values()))
        found = await result if inspect.isawaitable(result) else result
        if isinstance(found, str):
            raise TypeError("A tool search function must return a sequence of tool names")
        matches = dict.fromkeys(name for name in found if name in corpus)
        history = ModelRequest(self.context.messages, tools)
        revealed = set(history.revealed_tools)
        names = tuple(sorted(matches, key=lambda name: name in revealed))
        names = names[: self.config.max_results]
        if not names:
            return ToolResult("No matching tools found.")
        lines = "\n".join(f"- {name}: {corpus[name].description}" for name in names)
        return ToolResult(
            f"Found {len(names)} tools. You can call them from the next step on:\n{lines}",
            revealed_tools=names,
        )
