from collections.abc import Sequence
from dataclasses import replace

import pytest

from harnessed import Agent, Compaction, Context, Plugin, PluginScope, hook, needs, tool
from harnessed.hooks import Next, PrepareRequest
from harnessed.models import (
    AssistantMessage,
    ModelRequest,
    ToolCall,
    ToolDefinition,
    ToolKind,
    ToolMessage,
    ToolStatus,
    UserMessage,
)
from harnessed.plugins import ToolSearch
from harnessed.plugins.tool_search.ranking import rank_tools
from harnessed.testing import ScriptedModel, call
from harnessed.tools import ToolRegistry, ToolSpec
from tests._skills import own_tools


class Weather(Plugin):
    @tool(deferred=True, readonly=True, description="Forecast the weather for a city.")
    def weather_forecast(self, city: str) -> str:
        return f"Sunny in {city}"

    @tool(deferred=True, readonly=True, description="List the tides of a harbour.")
    def tide_table(self, harbour: str) -> str:
        return f"High tide in {harbour}"

    @tool(readonly=True, description="Tell the local time of a city.")
    def local_time(self, city: str) -> str:
        return f"Noon in {city}"


def tool_results(request: ModelRequest) -> list[ToolMessage]:
    return [message for message in request.messages if isinstance(message, ToolMessage)]


async def test_search_reveals_deferred_tools_without_changing_the_declarations():
    model = ScriptedModel(
        [
            call("search_tools", queries=["weather forecast"]),
            call("weather_forecast", city="Kiel"),
            "done",
        ]
    )
    agent = Agent(model=model, plugins=[Weather(), ToolSearch()])

    result = await agent.run("What is the weather in Kiel?")

    assert result.text == "done"
    first, after_search, after_call = model.requests
    declared = {definition.name: definition for definition in first.tools}
    assert declared["weather_forecast"].deferred
    assert declared["tide_table"].deferred
    assert not declared["local_time"].deferred
    assert declared["search_tools"].kind is ToolKind.TOOL_SEARCH
    directory = declared["search_tools"].description
    assert "Weather (2 tools)" in directory
    assert 'weather_forecast — "Forecast the weather for a city."' in directory
    assert 'tide_table — "List the tides of a harbour."' in directory
    assert "local_time" not in directory
    assert '"properties"' not in directory
    assert first.revealed_tools == ()
    assert after_search.tools == first.tools == after_call.tools
    (found,) = tool_results(after_search)
    assert found.revealed_tools == ("weather_forecast",)
    assert after_search.revealed_tools == after_call.revealed_tools == ("weather_forecast",)
    assert "weather_forecast: Forecast the weather for a city." in found.text
    assert tool_results(after_call)[-1].text == "Sunny in Kiel"


class Calendar(Plugin):
    tool_search_description = "Check availability and manage appointments."

    @tool(deferred=True, readonly=True, description="List calendar events.")
    def list_events(self, start: str, end: str) -> str:
        return f"{start} to {end}"

    @tool(deferred=True, when=lambda: False, description="Private operation.")
    def remove_event(self) -> None: ...


async def test_source_description_guides_discovery_without_affecting_the_ranking():
    model = ScriptedModel(
        [
            call("search_tools", queries=["availability"]),
            call("search_tools", queries=["list_events"]),
            "done",
        ]
    )
    agent = Agent(model=model, plugins=[Calendar(), ToolSearch()])
    async with agent.session() as session:
        await session.run("Habe ich morgen Nachmittag noch was frei?")
        assert "Calendar" not in session.tools["search_tools"].description
        assert session.tools["list_events"].description == "List calendar events."

    first, after_miss, after_hit = model.requests
    directory = first.tool_search.description
    assert directory.count("Check availability and manage appointments.") == 1
    assert "Calendar (1 tool)" in directory
    assert "list_events" in directory
    assert "List calendar events." not in directory
    assert "remove_event" not in directory
    assert "Private operation." not in directory
    assert after_miss.revealed_tools == ()
    assert after_hit.revealed_tools == ("list_events",)
    assert first.tools == after_miss.tools == after_hit.tools
    assert "List calendar events." in tool_results(after_hit)[-1].text


class RestrictTools(Plugin):
    @hook(PrepareRequest)
    async def restrict(self, _event: PrepareRequest, next_: Next[ModelRequest]) -> ModelRequest:
        request = await next_()
        tools = tuple(t for t in request.tools if t.name not in {"tide_table", "list_events"})
        return replace(request, tools=tools)


async def test_directory_reflects_the_final_request_after_filters_and_unmount():
    model = ScriptedModel(["one", "two"])
    agent = Agent(model=model, plugins=[RestrictTools(), Calendar(), ToolSearch()])
    async with agent.session() as session:
        async with session.mount(Weather()):
            await session.run("First")
        await session.run("Second")

    first, second = model.requests
    directory = first.tool_search.description
    assert "weather_forecast" in directory
    assert "tide_table" not in directory
    assert "Calendar" not in directory
    assert "availability" not in directory
    assert second.tool_search is None
    search = next(tool for tool in second.tools if tool.kind is ToolKind.TOOL_SEARCH)
    assert "weather_forecast" not in search.description


def test_tool_search_description_must_be_text():
    with pytest.raises(TypeError, match="tool_search_description"):

        class InvalidDescription(Plugin):
            tool_search_description = 42


class Inventory(Plugin):
    registry = needs(ToolRegistry)

    def __init__(self, names: tuple[str, ...], *, name: str = "Inventory") -> None:
        super().__init__(name=name)
        self.names = names

    async def setup(self, scope: PluginScope) -> None:
        for name in self.names:
            self.registry.register(
                self.lookup,
                name=name,
                description="Search the catalog for " + "商品" * 50,
                owner=scope,
                deferred=True,
                readonly=True,
            )

    def lookup(self) -> str:
        return "in stock"


async def test_listing_falls_back_to_names_and_is_stable_across_registration_order():
    names = tuple(f"product_{index}" for index in range(60))
    model = ScriptedModel(["one", "two"])
    agent = Agent(model=model, plugins=[ToolSearch()])
    async with agent.session() as session:
        base = session.tools["search_tools"].description
        async with session.mount(Inventory(names)):
            await session.run("First")
        async with session.mount(Inventory(names[::-1])):
            await session.run("Second")

    first, second = model.requests
    directory = first.tool_search.description.removeprefix(base)
    assert len(directory.encode()) <= 4096
    assert "product_59" in directory
    assert "Search the catalog" not in directory
    assert first.tool_search == second.tool_search


async def test_a_large_source_shrinks_without_hiding_small_sources_or_limiting_search():
    names = tuple(f"product_{index}" for index in range(500))
    model = ScriptedModel([call("search_tools", queries=["product_499"]), "done"])
    agent = Agent(model=model, plugins=[Inventory(names), Weather(), ToolSearch()])
    await agent.run("Is item 499 in stock?")

    first, second = model.requests
    directory = first.tool_search.description
    assert "Inventory (500 tools)" in directory
    assert "product_499" not in directory
    assert "Forecast the weather for a city." in directory
    assert "product_499" in second.revealed_tools
    assert first.tool_search == second.tool_search


async def test_excess_sources_are_counted_within_the_byte_limit():
    sources = [
        Inventory((f"item_{i}",), name=f"warehouse_{i:03d}_" + "商品" * 20) for i in range(40)
    ]
    model = ScriptedModel(["done"])
    agent = Agent(model=model, plugins=[*sources, ToolSearch()])
    async with agent.session() as session:
        base = session.tools["search_tools"].description
        await session.run("Inventory?")

    directory = model.requests[0].tool_search.description.removeprefix(base)
    assert "warehouse_000" in directory
    assert "more sources" in directory
    assert len(directory.encode()) <= 4096


async def test_reveals_accumulate_in_order_of_first_discovery():
    model = ScriptedModel(
        [
            call("search_tools", queries=["tides"]),
            call("search_tools", queries=["weather", "tides"]),
            "done",
        ]
    )
    await Agent(model=model, plugins=[Weather(), ToolSearch()]).run("Plan a trip")

    assert model.requests[-1].revealed_tools == ("tide_table", "weather_forecast")


async def test_a_search_without_matches_reveals_nothing():
    model = ScriptedModel([call("search_tools", queries=["stock prices"]), "done"])
    await Agent(model=model, plugins=[Weather(), ToolSearch()]).run("Prices?")

    (result,) = tool_results(model.requests[-1])
    assert result.text == "No matching tools found."
    assert result.revealed_tools == ()
    assert model.requests[-1].revealed_tools == ()


async def test_blank_queries_are_rejected_without_a_reveal():
    model = ScriptedModel([call("search_tools", queries=["  "]), "done"])
    await Agent(model=model, plugins=[Weather(), ToolSearch()]).run("?")

    (result,) = tool_results(model.requests[-1])
    assert result.status is ToolStatus.ERROR
    assert "non-empty search query" in result.text


async def test_a_custom_search_function_ranks_and_the_result_limit_applies():
    seen: list[tuple[list[str], list[str]]] = []

    async def search(queries: Sequence[str], tools: Sequence[ToolDefinition]) -> list[str]:
        seen.append((list(queries), [definition.name for definition in tools]))
        return ["unknown_tool", "tide_table", "local_time", "weather_forecast", "tide_table"]

    model = ScriptedModel([call("search_tools", queries=["anything"]), "done"])
    agent = Agent(model=model, plugins=[Weather(), ToolSearch(search=search, max_results=1)])
    await agent.run("?")

    assert seen == [(["anything"], ["weather_forecast", "tide_table"])]
    assert tool_results(model.requests[-1])[-1].revealed_tools == ("tide_table",)


async def test_deferral_only_hides_the_schema_and_does_not_gate_execution():
    model = ScriptedModel([call("weather_forecast", city="Kiel"), "done"])
    await Agent(model=model, plugins=[Weather(), ToolSearch()]).run("Weather?")

    assert tool_results(model.requests[-1])[-1].text == "Sunny in Kiel"
    assert model.requests[-1].revealed_tools == ()


async def test_without_tool_search_deferred_tools_are_declared_as_usual():
    model = ScriptedModel(["done"])
    await Agent(model=model, plugins=[Weather()]).run("?")

    (request,) = model.requests
    assert request.tool_search is None
    assert {definition.name for definition in own_tools(request.tools)} == {
        "weather_forecast",
        "tide_table",
        "local_time",
    }


async def test_compaction_that_summarizes_the_search_hides_the_tools_again():
    model = ScriptedModel(
        [
            call("search_tools", queries=["weather"]),
            "searched",
            "summary",
            "after compaction",
        ]
    )
    agent = Agent(
        model=model,
        plugins=[Weather(), ToolSearch()],
        context=Context(compaction=Compaction(trigger=lambda state: False, keep_last_steps=1)),
    )
    async with agent.session() as session:
        await session.run("Find the weather tool")
        assert model.requests[-1].revealed_tools == ("weather_forecast",)
        applied = await session.compact()
        assert applied is not None
        await session.run("Again")

    assert model.requests[-1].revealed_tools == ()
    assert not tool_results(model.requests[-1])


def search_request(result: ToolMessage, *tools: ToolDefinition) -> ModelRequest:
    search = ToolCall("search_tools", {"queries": ["weather"]}, "search")
    return ModelRequest(
        (UserMessage("?"), AssistantMessage(tool_calls=(search,)), result),
        (
            ToolDefinition("search_tools", "", {}, kind=ToolKind.TOOL_SEARCH),
            ToolDefinition("weather_forecast", "", {}, deferred=True),
            *tools,
        ),
    )


@pytest.mark.parametrize(
    ("result", "revealed"),
    [
        (ToolMessage("ok", tool_call_id="search", revealed_tools=("weather_forecast",)), True),
        (
            ToolMessage(
                "failed",
                tool_call_id="search",
                status=ToolStatus.ERROR,
                revealed_tools=("weather_forecast",),
            ),
            False,
        ),
        (ToolMessage("ok", tool_call_id="other", revealed_tools=("weather_forecast",)), False),
    ],
)
def test_only_successful_search_results_reveal_tools(result, revealed):
    request = search_request(result)

    assert request.revealed_tools == (("weather_forecast",) if revealed else ())


def test_reveals_name_only_deferred_tools_of_the_request():
    result = ToolMessage(
        "ok", tool_call_id="search", revealed_tools=("local_time", "gone", "weather_forecast")
    )
    request = search_request(result, ToolDefinition("local_time", "", {}))

    assert request.revealed_tools == ("weather_forecast",)


def test_the_tool_search_tool_cannot_be_deferred():
    with pytest.raises(ValueError, match="cannot itself be deferred"):
        ToolSpec(deferred=True, kind=ToolKind.TOOL_SEARCH)


async def test_tools_not_revealed_yet_come_first_within_the_result_limit():
    model = ScriptedModel(
        [
            call("search_tools", queries=["weather"]),
            call("search_tools", queries=["weather", "tides"]),
            "done",
        ]
    )
    await Agent(model=model, plugins=[Weather(), ToolSearch(max_results=1)]).run("Plan a trip")

    first, second = tool_results(model.requests[-1])
    assert first.revealed_tools == ("weather_forecast",)
    assert second.revealed_tools == ("tide_table",)


WEATHER = ToolDefinition("weather_forecast", "Forecast the weather for a city.", {})
TIDES = ToolDefinition(
    "tide_table",
    "List the tides of a harbour.",
    {"properties": {"harbour": {"type": "string", "description": "The port to look up"}}},
)
REPORT = ToolDefinition("send_report", "Send a report, for example a weather report.", {})


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("the weather in the city", ["weather_forecast"]),
        ("forecasts", ["weather_forecast"]),
        ("tide", ["tide_table"]),
        ("port", ["tide_table"]),
        ("stock prices", []),
    ],
    ids=["function-words", "plural-query", "plural-description", "parameters", "no-match"],
)
def test_the_default_ranking_matches_meaningful_words(query, expected):
    assert rank_tools([query], [WEATHER, TIDES]) == expected


def test_the_default_ranking_splits_camel_case_names():
    quote = ToolDefinition("getStockQuote", "", {})

    assert rank_tools(["stock quote"], [WEATHER, quote]) == ["getStockQuote"]


def test_a_name_match_outranks_a_description_match():
    email = ToolDefinition("send_email", "Send a message.", {})
    notify = ToolDefinition("notify", "Post a notification, for example an email or a chat.", {})

    assert rank_tools(["email"], [notify, email]) == ["send_email", "notify"]


def test_matches_far_below_the_best_one_are_left_out():
    assert rank_tools(["weather forecast"], [REPORT, WEATHER]) == ["weather_forecast"]


def test_each_query_contributes_its_best_match_before_any_second_best():
    assert rank_tools(["weather", "tide"], [REPORT, WEATHER, TIDES]) == [
        "weather_forecast",
        "tide_table",
        "send_report",
    ]
