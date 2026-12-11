from collections.abc import Mapping, Sequence
from typing import Annotated, assert_type

from harnessed import Plugin, PluginConfig, tool
from harnessed.kernel import Inject
from harnessed.tools import ToolParameter


class SearchOptions(PluginConfig):
    archives: bool = False


def supports_archives(options: Inject[SearchOptions]) -> bool:
    return options.archives


type IncludeArchived = Annotated[bool, ToolParameter(when=supports_archives)]


def open_sections(options: Inject[SearchOptions]) -> Sequence[str]:
    return ["current", "archive"] if options.archives else ["current"]


class Search(Plugin[SearchOptions]):
    def can_search_archives(self) -> bool:
        assert_type(self.config, SearchOptions)
        return self.config.archives

    def recent_queries(self) -> Mapping[str, str]:
        return {"q1": "The last query of this session."}

    @tool
    def search(
        self,
        query: str,
        *,
        include_archived: Annotated[bool, ToolParameter(when=can_search_archives)] = False,
    ) -> str:
        assert_type(include_archived, bool)
        return query

    @tool
    def repeat(
        self,
        query: Annotated[str, ToolParameter(choices=recent_queries)],
        section: Annotated[str | None, ToolParameter(choices=open_sections)] = None,
    ) -> str:
        assert_type(query, str)
        assert_type(section, str | None)
        return query


def check_parameter_metadata(search: Search) -> None:
    assert_type(search.search("notes", include_archived=True), str)
    assert_type(ToolParameter(), ToolParameter)
    ToolParameter(when=False)  # ty: ignore[invalid-argument-type]
    assert_type(ToolParameter(when=supports_archives), ToolParameter)
    assert_type(ToolParameter(choices=["current", "archive"]), ToolParameter)
    assert_type(ToolParameter(choices={"current": "Records still in use."}), ToolParameter)
    assert_type(ToolParameter(choices=open_sections), ToolParameter)
