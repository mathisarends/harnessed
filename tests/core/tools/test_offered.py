from dataclasses import dataclass, field
from typing import Annotated, TypedDict

import pytest
from pydantic import BaseModel, Field

from harnessed import Agent, Plugin, tool
from harnessed.kernel import Scope
from harnessed.models import ToolDefinition, ToolResult, freeze, to_dict
from harnessed.plugins import ToolSearch
from harnessed.testing import ScriptedModel
from harnessed.tools import ToolRegistry
from harnessed.tools.directory import ToolSearchSource
from tests._skills import SKILL_TOOLS


class Page(BaseModel):
    title: str = "Untitled"


@dataclass
class Entry:
    name: str
    tags: list[str] = field(default_factory=list)


class Partial(TypedDict, total=False):
    note: str


class Opaque:
    pass


type Titled = Annotated[Page, Field(description="A page")]


async def _returned(annotation: object) -> dict:
    async with Scope() as scope:
        registry = ToolRegistry(scope)

        def look_up():
            return None

        look_up.__annotations__["return"] = annotation
        registry.tool(look_up)
        (offered,) = registry.offered
        return to_dict(offered.returns)


@pytest.mark.parametrize(
    ("annotation", "schema"),
    [
        pytest.param(str, {"type": "string"}, id="text"),
        pytest.param(None, {"type": "null"}, id="none"),
        pytest.param(ToolResult, {"type": "string"}, id="tool-result"),
        pytest.param(list[int], {"type": "array", "items": {"type": "integer"}}, id="list"),
        pytest.param(Opaque, {}, id="without-schema"),
    ],
)
async def test_an_offered_tool_describes_its_result(annotation, schema):
    assert await _returned(annotation) == schema


@pytest.mark.parametrize("annotation", [Page, Titled])
async def test_a_defaulted_result_field_is_always_there(annotation):
    schema = await _returned(annotation)

    assert schema["required"] == ["title"]


async def test_an_optional_key_of_a_typed_dict_stays_optional():
    schema = await _returned(Partial)

    assert "required" not in schema


async def test_a_dataclass_or_a_ready_result_may_be_either():
    schema = await _returned(Entry | ToolResult)

    record, text = schema["anyOf"]
    assert record["required"] == ["name", "tags"]
    assert text == {"type": "string"}


async def test_a_converted_result_is_text_unless_its_converter_keeps_the_structure():
    async with Scope() as scope:
        registry = ToolRegistry(scope)

        @registry.tool
        def look_up() -> Page:
            return Page()

        def returned() -> object:
            (offered,) = registry.offered
            return offered.returns.get("type")

        assert returned() == "object"
        owner = scope.extend()
        registry.result_converter(Page, lambda page: ToolResult(page.title), owner=owner)
        assert returned() == "string"
        registry.result_converter(
            Page, lambda page: ToolResult(page.title), structured=True, owner=owner
        )
        assert returned() == "object"
        await owner.aclose()
        assert returned() == "object"


async def test_a_remote_tool_returns_its_declared_schema_or_text():
    async def answer(_arguments, _context) -> ToolResult:
        return ToolResult("[1]")

    parameters = freeze({"type": "object", "properties": {}})
    numbers = freeze({"type": "array", "items": {"type": "integer"}})
    async with Agent(model=ScriptedModel([])).session() as session:
        registry = session.scope[ToolRegistry]
        for name, returns in (("numbers", numbers), ("text", None)):
            registry.register_external(
                ToolDefinition(name, "", parameters), answer, owner=session.scope, returns=returns
            )
        offered = {tool.info.definition.name: to_dict(tool.returns) for tool in registry.offered}

    assert offered["numbers"] == {"type": "array", "items": {"type": "integer"}}
    assert offered["text"] == {"type": "string"}


async def test_offered_tools_name_the_plugin_they_come_from():
    class Library(Plugin):
        tool_search_description = "Books and readers."

        @tool(when=lambda self: False)
        def closed(self) -> str:
            return ""

        @tool
        def lend(self, title: str) -> str:
            return title

    agent = Agent(model=ScriptedModel(["done"]), plugins=[Library(), ToolSearch()])
    async with agent.session() as session:
        offered = {
            tool.info.definition.name: tool.source for tool in session.scope[ToolRegistry].offered
        }

    assert {name for name in offered if name not in SKILL_TOOLS} == {"lend", "search_tools"}
    assert offered["lend"] == ToolSearchSource("Library", "Books and readers.")
