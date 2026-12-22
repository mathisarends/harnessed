import pytest

from harnessed import Agent, Plugin, tool
from harnessed.models import SystemMessage, freeze
from harnessed.testing import ScriptedModel, call

pytest.importorskip("pydantic_monty")

from harnessed.plugins.code_mode import CodeMode
from harnessed.plugins.code_mode.signatures import function_name, render_signature

NODE = {
    "type": "object",
    "title": "Node",
    "properties": {
        "name": {"type": "string"},
        "children": {"type": "array", "items": {"$ref": "#/$defs/Node"}},
    },
    "required": ["name"],
}


def _render(parameters: dict, returns: dict, description: str = "") -> str:
    signature = render_signature(
        "look_up", freeze(parameters), freeze(returns), description=description
    )
    return signature.text


def _parameters(schema: dict, *, required: bool = True) -> dict:
    return {
        "type": "object",
        "properties": {"value": schema},
        "required": ["value"] if required else [],
    }


@pytest.mark.parametrize(
    ("schema", "annotation"),
    [
        pytest.param({"type": "string"}, "str", id="string"),
        pytest.param({"type": ["integer", "null"]}, "int | None", id="type-list"),
        pytest.param({"enum": ["a", 1, None]}, 'Literal["a", 1, None]', id="enum"),
        pytest.param({"const": "a"}, 'Literal["a"]', id="const"),
        pytest.param(
            {"anyOf": [{"type": "number"}, {"type": "array", "items": {"type": "boolean"}}]},
            "float | list[bool]",
            id="any-of",
        ),
        pytest.param({"type": "array"}, "list[Any]", id="untyped-list"),
        pytest.param({"type": "object"}, "dict[str, Any]", id="untyped-object"),
        pytest.param(
            {"type": "object", "additionalProperties": {"type": "integer"}},
            "dict[str, int]",
            id="mapping",
        ),
        pytest.param({}, "Any", id="undeclared"),
        pytest.param({"$ref": "https://example.com/schema"}, "Any", id="remote-reference"),
        pytest.param({"$ref": "#/$defs/Missing"}, "Any", id="missing-reference"),
    ],
)
def test_a_schema_becomes_an_annotation(schema, annotation):
    assert _render(_parameters(schema), schema) == (
        f"async def look_up(*, value: {annotation}) -> {annotation}"
    )


@pytest.mark.parametrize(
    ("schema", "argument"),
    [
        pytest.param({"type": "integer", "default": 3}, "value: int = 3", id="default"),
        pytest.param({"type": "string", "default": "a"}, 'value: str = "a"', id="text-default"),
        pytest.param({"type": "integer"}, "value: int = ...", id="unknown-default"),
    ],
)
def test_an_optional_argument_shows_its_default(schema, argument):
    rendered = _render(_parameters(schema, required=False), {"type": "null"})

    assert rendered == f"async def look_up(*, {argument}) -> None"


def test_records_are_declared_once_and_may_refer_to_themselves():
    root = {"$defs": {"Node": NODE}, "type": "array", "items": {"$ref": "#/$defs/Node"}}

    assert _render({"type": "object"}, root) == (
        "async def look_up() -> list[Node]\n"
        "class Node(TypedDict): name: str; children: NotRequired[list[Node]]"
    )


def test_an_unnamed_result_is_named_after_its_function():
    returns = {"type": "object", "properties": {"a b": {"type": "string"}}, "required": ["a b"]}

    assert _render({"type": "object"}, returns) == (
        'async def look_up() -> LookUpResult\nclass LookUpResult(TypedDict): "a b": str'
    )


def test_descriptions_of_arguments_and_fields_are_kept():
    returns = {
        "type": "object",
        "title": "Found",
        "properties": {"total": {"type": "integer", "description": "All pages"}},
        "required": ["total"],
    }
    parameters = _parameters({"type": "string", "description": "What to\nfind"})

    assert _render(parameters, returns, "Look something up.\nIt is fast.") == (
        "async def look_up(*, value: str) -> Found\n"
        "    # Look something up.\n"
        "    # It is fast.\n"
        "    # value: What to find\n"
        "class Found(TypedDict):\n"
        "    total: int  # All pages"
    )


@pytest.mark.parametrize(
    ("tool_name", "taken", "expected"),
    [
        pytest.param("docs__search", (), "docs__search", id="unchanged"),
        pytest.param("get-page.v2", (), "get_page_v2", id="invalid-characters"),
        pytest.param("3d_view", (), "_3d_view", id="leading-digit"),
        pytest.param("print", (), "print_", id="builtin"),
        pytest.param("import", (), "import_", id="keyword"),
        pytest.param("get_page", ("get_page",), "get_page2", id="taken"),
    ],
)
def test_a_tool_name_becomes_a_free_identifier(tool_name, taken, expected):
    assert function_name(tool_name, taken) == expected


class Pages(Plugin):
    @tool(name="get-page", readonly=True, description="Read a page.")
    def get_page(self, number: int) -> str:
        return f"dash {number}"

    @tool(name="get_page", readonly=True, description="Read a page by its title.")
    def get_page_by_title(self, title: str) -> str:
        return f"underscore {title}"

    @tool(name="print", readonly=True, description="Print a page on paper.")
    def print_page(self) -> str:
        return "printed"


async def _prompt(*plugins: Plugin) -> str:
    model = ScriptedModel(["done"])
    await Agent(model=model, plugins=plugins).run("go")
    texts = [m.text for m in model.requests[0].messages if isinstance(m, SystemMessage)]
    return "\n".join(texts)


async def test_clashing_tool_names_stay_callable():
    code = (
        "[await get_page(number=1), await get_page2(title='a'), await print_(), "
        "signature('get_page2')]"
    )
    model = ScriptedModel([call("run_code", code=code), "done"])

    result = await Agent(model=model, plugins=[Pages(), CodeMode()]).run("go")

    assert result.tool_calls[0][1].text == (
        '["dash 1", "underscore a", "printed", "async def get_page2(*, title: str) -> str'
        '  # Read a page by its title."]'
    )


async def test_a_full_catalog_names_what_it_leaves_out():
    complete = await _prompt(Pages(), CodeMode())
    shortened = await _prompt(Pages(), CodeMode(max_catalog_chars=90))
    empty = await _prompt(Pages(), CodeMode(max_catalog_chars=0))

    assert "more, shown by" not in complete
    assert "async def get_page(*, number: int) -> str  # Read a page." in shortened
    assert '+2 more, shown by print(signature("name")): get_page2, print_' in shortened
    assert '+3 more, shown by print(signature("name")): get_page, get_page2, print_' in empty
