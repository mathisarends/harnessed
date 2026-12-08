from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Annotated

import pytest
from pydantic import Field

from harnessed import Agent, Plugin, Service, tool
from harnessed.kernel import Inject, Scope
from harnessed.models import ToolCall, ToolStatus
from harnessed.testing import ScriptedModel, call
from harnessed.tools import ToolAvailability, ToolParameter, ToolRegistry
from tests._skills import SKILL_TOOLS, own_tools

SEARCH = "The search button below the form."
RESET = "Clears every field of the form."


class Form(Plugin):
    """A form whose controls change when one of them is pressed."""

    def __init__(self, controls: dict[str, str]) -> None:
        super().__init__()
        self.controls = controls
        self.pressed: list[str] = []

    def pressable(self) -> Mapping[str, str]:
        return self.controls

    @tool
    def press(
        self,
        control: Annotated[
            str, Field(description="The control to press."), ToolParameter(choices=pressable)
        ],
    ) -> str:
        """Press a control of the form."""
        self.pressed.append(control)
        self.controls.pop(control)
        return f"pressed {control}"


async def test_request_offers_the_current_choices_with_their_descriptions() -> None:
    form = Form({"e7": SEARCH, "e9": RESET})
    model = ScriptedModel([call(form.press, control="e7"), "done"])
    async with Agent(model=model, plugins=[form]).session() as session:
        offered = session.tools["press"]
        result = await session.run("Search")

    assert own_tools(model.requests[0].tools) == (offered,)
    assert offered.parameters["required"] == ("control",)
    assert offered.parameters["properties"]["control"] == {
        "type": "string",
        "anyOf": (
            {"const": "e7", "description": SEARCH},
            {"const": "e9", "description": RESET},
        ),
        "title": "Control",
        "description": "The control to press.",
    }
    assert result.tool_calls[0][1].text == "pressed e7"


async def test_choices_follow_the_plugin_state_from_step_to_step() -> None:
    form = Form({"e7": SEARCH, "e9": RESET})
    model = ScriptedModel([call(form.press, control="e7"), "done"])
    async with Agent(model=model, plugins=[form]).session() as session:
        await session.run("Search")

    later = model.requests[1].tools[0].parameters["properties"]["control"]
    assert later["anyOf"] == ({"const": "e9", "description": RESET},)


@pytest.mark.parametrize("value", ["e1", "", 7, None, ["e7"]])
async def test_value_outside_the_current_choices_never_reaches_the_tool(value: object) -> None:
    form = Form({"e7": SEARCH})
    async with Agent(model=ScriptedModel([]), plugins=[form]).session() as session:
        result = await session.scope[ToolRegistry].execute(ToolCall("press", {"control": value}))
        pressed = session.plugin(form).pressed

    assert result.status is ToolStatus.ERROR
    assert pressed == []


async def test_offered_value_that_left_the_choices_is_refused_before_it_runs() -> None:
    form = Form({"e7": SEARCH, "e9": RESET})
    model = ScriptedModel([call(form.press, control="e7"), call(form.press, control="e7"), "done"])
    async with Agent(model=model, plugins=[form]).session() as session:
        result = await session.run("Search twice")
        pressed = session.plugin(form).pressed

    assert pressed == ["e7"]
    refused = result.tool_calls[1][1]
    assert refused.is_error
    assert refused.text == "Argument 'control' must be one of its current choices"


async def test_refusal_comes_before_the_approval_policy_is_asked() -> None:
    form = Form({"e7": SEARCH})
    async with Agent(model=ScriptedModel([]), plugins=[form]).session() as session:
        registry = session.scope[ToolRegistry]
        accepted = registry.check_enabled(
            registry.plan(ToolCall("press", {"control": "e7"})), scope=session.scope
        )
        refused = registry.check_enabled(
            registry.plan(ToolCall("press", {"control": "e1"})), scope=session.scope
        )

    assert accepted is None
    assert refused is not None
    assert refused.text == "Argument 'control' must be one of its current choices"


async def test_required_parameter_without_choices_takes_the_tool_out_of_the_request() -> None:
    form = Form({"e7": SEARCH})
    model = ScriptedModel([call(form.press, control="e7"), "done"])
    async with Agent(model=model, plugins=[form]).session() as session:
        await session.run("Search")
        explanation = session.tools.explain(Form.press)
        resolved = session.tools.resolve(Form.press)
        names = session.tools.names

    assert own_tools(model.requests[1].tools) == ()
    assert names == SKILL_TOOLS
    assert resolved is None
    assert explanation.availability is ToolAvailability.DISABLED


class Shelf(Plugin):
    """A shelf whose filters are optional and may run out."""

    def __init__(self, sections: Sequence[str]) -> None:
        super().__init__()
        self.sections = sections

    def open_sections(self) -> Sequence[str]:
        return self.sections

    @tool
    def browse(
        self, section: Annotated[str | None, ToolParameter(choices=open_sections)] = None
    ) -> str:
        """List what the shelf holds."""
        return f"section {section}"


async def test_sequence_of_values_becomes_an_enumeration_beside_none() -> None:
    async with Agent(
        model=ScriptedModel([]), plugins=[Shelf(["north", "south"])]
    ).session() as session:
        schema = session.tools["browse"].parameters
        registry = session.scope[ToolRegistry]
        picked = await registry.execute(ToolCall("browse", {"section": "south"}))
        declined = await registry.execute(ToolCall("browse", {"section": None}))
        omitted = await registry.execute(ToolCall("browse", {}))

    assert schema["properties"]["section"] == {
        "anyOf": ({"type": "string", "enum": ("north", "south")}, {"type": "null"}),
        "title": "Section",
        "default": None,
    }
    assert "required" not in schema
    assert [picked.text, declined.text, omitted.text] == [
        "section south",
        "section None",
        "section None",
    ]


async def test_optional_parameter_without_choices_leaves_the_schema() -> None:
    async with Agent(model=ScriptedModel([]), plugins=[Shelf([])]).session() as session:
        schema = session.tools["browse"].parameters
        registry = session.scope[ToolRegistry]
        omitted = await registry.execute(ToolCall("browse", {}))
        supplied = await registry.execute(ToolCall("browse", {"section": "north"}))

    assert schema["properties"] == {}
    assert omitted.text == "section None"
    assert supplied.is_error


class Lamp(Plugin):
    @tool
    def dim(
        self,
        direction: Annotated[
            str, ToolParameter(choices={"up": "One level brighter.", "down": "One level darker."})
        ],
    ) -> str:
        """Change the brightness by one level."""
        return f"dimmed {direction}"


async def test_fixed_choices_describe_each_value() -> None:
    async with Agent(model=ScriptedModel([]), plugins=[Lamp()]).session() as session:
        schema = session.tools["dim"].parameters["properties"]["direction"]
        refused = await session.scope[ToolRegistry].execute(ToolCall("dim", {"direction": "off"}))

    assert schema["anyOf"] == (
        {"const": "up", "description": "One level brighter."},
        {"const": "down", "description": "One level darker."},
    )
    assert refused.is_error


@dataclass
class Stock:
    items: dict[str, str] = field(default_factory=dict)


def in_stock(stock: Inject[Stock]) -> Mapping[str, str]:
    return stock.items


type Item = Annotated[
    str, Field(description="The item to reserve."), ToolParameter(choices=in_stock)
]


class Orders(Plugin):
    @tool
    def reserve(self, item: Item) -> str:
        """Reserve one item."""
        return f"reserved {item}"


async def test_choices_read_an_injected_service_and_keep_an_alias_description() -> None:
    stock = Stock({"a1": "A desk lamp."})
    agent = Agent(model=ScriptedModel([]), plugins=[Orders(), Service(Stock, stock)])
    async with agent.session() as session:
        first = session.tools["reserve"].parameters["properties"]["item"]
        stock.items["b2"] = "A floor lamp."
        second = session.tools["reserve"].parameters["properties"]["item"]

    assert first["description"] == "The item to reserve."
    assert [option["const"] for option in first["anyOf"]] == ["a1"]
    assert [option["const"] for option in second["anyOf"]] == ["a1", "b2"]


async def test_tool_whose_choices_miss_their_service_is_unavailable() -> None:
    async with Agent(model=ScriptedModel([]), plugins=[Orders()]).session() as session:
        explanation = session.tools.explain(Orders.reserve)
        names = session.tools.names

    assert names == SKILL_TOOLS
    assert explanation.availability is ToolAvailability.MISSING_SERVICES
    assert explanation.missing_services == (Stock,)


async def test_parameter_disabled_for_the_activation_never_reads_its_choices() -> None:
    def unreadable() -> Sequence[str]:
        raise AssertionError("choices of a disabled parameter were read")

    async with Scope() as scope:
        registry = ToolRegistry(scope)

        @registry.tool
        def browse(
            section: Annotated[str, ToolParameter(when=lambda: False, choices=unreadable)] = "all",
        ) -> str:
            return section

        schema = registry.definitions[0].parameters
        result = await registry.execute(ToolCall("browse", {}))

    assert schema["properties"] == {}
    assert result.text == "all"


@pytest.mark.parametrize("annotation", [int, bool, list[str], str | int])
def test_choices_require_a_string_parameter(annotation: object) -> None:
    def action(value: Annotated[annotation, ToolParameter(choices=["a"])]) -> str:  # ty: ignore[invalid-type-form] -- the parameter type is the test input
        return str(value)

    with pytest.raises(TypeError, match="must be annotated str or str \\| None"):
        ToolRegistry(Scope()).register(action)


@pytest.mark.parametrize("choices", ["ab", 3, [1, 2], {"a": 1}, {1: "a"}, {"a", "b"}])
def test_fixed_choices_of_another_shape_fail_at_the_annotation(choices: object) -> None:
    with pytest.raises(TypeError, match="sequence of strings or a mapping"):
        ToolParameter(choices=choices)  # ty: ignore[invalid-argument-type] -- the invalid shape is the test input


@pytest.mark.parametrize("case", ["argument", "context", "async", "awaitable"])
def test_invalid_choices_methods_fail_at_the_annotation_or_registration(case: str) -> None:
    from harnessed import ToolContext

    def model_argument(value: str) -> Sequence[str]:
        return [value]

    def per_call(context: Inject[ToolContext]) -> Sequence[str]:
        return [context.call_id]

    async def asynchronous() -> Sequence[str]:
        return ["a"]

    def awaitable():
        return asynchronous()

    method, match = {
        "argument": (model_argument, "Tool choices method parameters must use Inject"),
        "context": (per_call, "cannot depend on per-call ToolContext"),
        "async": (asynchronous, "must be synchronous"),
        "awaitable": (awaitable, "must be synchronous"),
    }[case]
    with pytest.raises(TypeError, match=match):
        marker = ToolParameter(choices=method)

        def action(value: Annotated[str, marker]) -> str:
            return value

        registry = ToolRegistry(Scope())
        registry.register(action)
        _ = registry.definitions


def test_choices_method_returning_another_shape_fails_the_request() -> None:
    def action(value: Annotated[str, ToolParameter(choices=lambda: "ab")]) -> str:
        return value

    registry = ToolRegistry(Scope())
    registry.register(action)
    with pytest.raises(TypeError, match="sequence of strings or a mapping"):
        _ = registry.definitions


def test_choices_alone_need_no_default_but_a_condition_still_does() -> None:
    def required(value: Annotated[str, ToolParameter(choices=["a"])]) -> str:
        return value

    def conditional(value: Annotated[str, ToolParameter(when=lambda: True, choices=["a"])]) -> str:
        return value

    registry = ToolRegistry(Scope())
    registry.register(required)
    assert [definition.parameters["required"] for definition in registry.definitions] == [
        ("value",),
    ]
    with pytest.raises(TypeError, match=r"value.*requires a default"):
        registry.register(conditional)
