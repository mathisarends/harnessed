import asyncio
import json
from collections.abc import Callable
from typing import override

import httpx2
import pytest
from pydantic import BaseModel, Field
from pydantic_ai import ModelHTTPError, RequestUsage
from pydantic_ai.models.decision import (
    ChoiceAnswer,
    ChoiceQuestion,
    DecisionAnswer,
    DecisionModel,
    DecisionModelSettings,
    DecisionQuestion,
    DecisionRequest,
    DecisionResponse,
    NoulAnswer,
    NoulQuestion,
)
from pydantic_ai.models.typesafe import TypeSafeModel
from pydantic_ai.providers.typesafe import TypeSafeProvider
from typesafe_sdk import AsyncTypeSafeClient

from harnessed import (
    Agent,
    ApprovalRules,
    Approvals,
    CurrentState,
    FinalStepPolicy,
    Limits,
    Plugin,
    ToolError,
    tool,
)
from harnessed.errors import ConfigError, DeclarationError, NotFoundError
from harnessed.events import ModelUsageRecordedEvent
from harnessed.experimental.autopilot import (
    Autopilot,
    AutopilotDecisionEvent,
    Done,
    HandOff,
    Options,
)
from harnessed.models import (
    Message,
    ModelInfo,
    StopReason,
    ToolCall,
    UsagePurpose,
    to_dict,
)
from harnessed.testing import ScriptedModel, call
from tests._crashes import WAIT_SECONDS, CrashingStore, finish

DECISION_TOKENS = 10_000
PLANNER = ModelInfo("planner", context_window=128_000, supports_structured_output=True)


class Page:
    def __init__(self, *, broken: bool = False) -> None:
        self.heading = "Search"
        self.destination = ""
        self.clicks: list[str] = []
        self.broken = broken


class Browser(Plugin):
    def __init__(self, page: Page) -> None:
        super().__init__()
        self.page = page

    @tool(description="Click an element.")
    async def click(self, ref: str) -> str:
        self.page.clicks.append(ref)
        if not self.page.broken:
            self.page.heading = {"search": "Cookies", "accept": "Results", "ice": "Details"}[ref]
        return f"clicked {ref}"

    @tool(description="Fill the destination.")
    async def fill(self, text: str) -> str:
        self.page.destination = text
        return f"filled {text}"


class Trip(BaseModel):
    goal: str = Field(description="The goal in one sentence.")
    destination: str
    done_when: str = "Does `page.heading` show one train?"


class TrainPilot(Autopilot[Trip]):
    def __init__(self, model: DecisionModel, page: Page) -> None:
        super().__init__(model)
        self.page = page

    @override
    async def next_action(self, task: Trip) -> ToolCall | HandOff | Done:
        options = Options()
        match self.page.heading:
            case "Search":
                options.add(
                    "fill in", "Enters the destination", Browser.fill, text=task.destination
                )
                options.add("press Search", "Submits the form", Browser.click, ref="search")
            case "Cookies":
                options.add("accept all", None, Browser.click, ref="accept")
                options.add("decline", None, Browser.click, ref="accept")
            case "Results":
                options.add("open ICE", {"what": "Direct"}, Browser.click, ref="ice")
            case _:
                pass
        questions: dict[str, DecisionQuestion] = {"done": NoulQuestion(instructions=task.done_when)}
        if options.criteria:
            questions["action"] = ChoiceQuestion(
                instructions={"question": "Which action brings `goal` closer?"},
                criteria=options.criteria,
            )
        answers = await self.decide(
            state={
                "goal": task.goal,
                "page": {"heading": self.page.heading, "destination": self.page.destination},
            },
            questions=questions,
            recent_actions=[action.result for action in self.recent(3)],
        )
        if answers.nouls["done"].noul > 0.9:
            return Done(f"Reached {self.page.heading}.")
        action = answers.choices["action"]
        if action.probabilities[action.choice] < 0.8:
            return HandOff(f"Unsure on {self.page.heading}.")
        return options[action.choice]


def decide_trip(name: str, question: DecisionQuestion, state: dict) -> DecisionAnswer:
    page = state["page"]
    if not isinstance(question, ChoiceQuestion):
        return NoulAnswer(noul=0.97 if page["heading"] == "Details" else 0.03)
    choice = next(iter(question.criteria))
    if page["heading"] == "Search" and page["destination"]:
        choice = "press Search"
    probability = 0.5 if page["heading"] == "Cookies" else 0.95
    return ChoiceAnswer(choice=choice, confidence=probability, probabilities={choice: probability})


class RuleModel(DecisionModel):
    def __init__(
        self,
        rule: Callable[[str, DecisionQuestion, dict], DecisionAnswer] = decide_trip,
        *,
        failures: int = 0,
    ) -> None:
        super().__init__()
        self.rule = rule
        self.failures = failures
        self.requests: list[DecisionRequest] = []

    @property
    def model_name(self) -> str:
        return "rules"

    @property
    def system(self) -> str:
        return "offline"

    @property
    def base_url(self) -> str | None:
        return None

    @override
    async def decide(
        self, request: DecisionRequest, model_settings: DecisionModelSettings
    ) -> DecisionResponse:
        self.requests.append(request)
        if self.failures:
            self.failures -= 1
            raise ModelHTTPError(503, "rules")
        assert isinstance(request.state, dict)
        answers = {
            name: self.rule(name, question, request.state)
            for name, question in request.questions.items()
        }
        usage = RequestUsage(input_tokens=DECISION_TOKENS)
        return DecisionResponse(answers=answers, model_name="rules-1", usage=usage)


TASK = {"goal": "Open the direct train to Hamburg", "destination": "Hamburg"}


def start() -> object:
    return call("autopilot", **TASK)


def planner(*responses) -> ScriptedModel:
    return ScriptedModel(responses, info=PLANNER)


def train_agent(model: ScriptedModel, pilot: DecisionModel, page: Page, **options) -> Agent:
    return Agent(model=model, plugins=[Browser(page), TrainPilot(pilot, page)], **options)


def report(messages: tuple[Message, ...]) -> str:
    return next(m.text for m in reversed(messages) if m.text.startswith("[autopilot]"))


async def test_the_autopilot_acts_until_it_hands_off_and_continues_after_the_planner():
    page = Page()
    model = planner(start(), call(Browser.click, ref="accept"), "Found it.")
    pilot = RuleModel()

    result = await train_agent(model, pilot, page).run("Find a direct train to Hamburg")

    assert result.text == "Found it."
    assert page.clicks == ["search", "accept", "ice"]
    assert len(model.requests) == 3
    assert len(pilot.requests) == 5


async def test_the_task_model_is_the_tool_schema():
    model = planner("Nothing to do.")

    await train_agent(model, RuleModel(), Page()).run("Hello")

    schema = next(tool for tool in model.requests[0].tools if tool.name == "autopilot").parameters
    assert list(schema["properties"]) == ["goal", "destination", "done_when"]
    assert schema["properties"]["goal"]["description"] == "The goal in one sentence."


async def test_the_planner_reads_a_report_instead_of_the_autopilot_steps():
    model = planner(start(), call(Browser.click, ref="accept"), "Found it.")

    await train_agent(model, RuleModel(), Page()).run("Find a direct train to Hamburg")

    first, handed_over, finished = (request.messages for request in model.requests)
    assert report(handed_over).splitlines() == [
        "[autopilot] Unsure on Cookies.",
        "Actions since your last step:",
        '- fill {"text": "Hamburg"}: filled Hamburg',
        '- click {"ref": "search"}: clicked search',
        "Take one step with a tool call and the autopilot continues after it.",
    ]
    assert report(finished).startswith("[autopilot] Reached Details.")
    assert handed_over[: len(first)] == first
    assert finished[: len(handed_over)] == handed_over
    calls = [item.name for message in finished for item in message.tool_calls]
    assert calls == ["autopilot", "click"]


async def test_the_decision_model_gets_exactly_what_next_action_wrote():
    pilot = RuleModel()
    model = planner(start(), call(Browser.click, ref="accept"), "Found it.")

    result = await train_agent(model, pilot, Page()).run("Find a direct train to Hamburg")

    second = pilot.requests[1]
    assert second.state == {
        "goal": TASK["goal"],
        "page": {"heading": "Search", "destination": "Hamburg"},
        "recent_actions": ["filled Hamburg"],
    }
    assert pilot.requests[3].state["recent_actions"] == [
        "filled Hamburg",
        "clicked search",
        "clicked accept",
    ]
    events = [event for event in result.events if isinstance(event, AutopilotDecisionEvent)]
    recorded = [to_dict(event.state) for event in events]
    assert recorded == [request.state for request in pilot.requests]
    assert events[1].questions["action"]["criteria"] == second.questions["action"].criteria
    assert events[1].answers["action"]["choice"] == "press Search"
    assert (events[1].model, events[1].input_tokens) == ("rules-1", DECISION_TOKENS)


async def test_undescribed_options_stay_in_the_recorded_question():
    model = planner(start(), "Which one?")

    result = await train_agent(model, RuleModel(), Page()).run("Find a direct train to Hamburg")

    cookies = [event for event in result.events if isinstance(event, AutopilotDecisionEvent)][-1]
    assert cookies.questions["action"]["criteria"] == {"accept all": None, "decline": None}


async def test_decisions_are_billed_to_the_decision_model():
    model = planner(start(), call(Browser.click, ref="accept"), "Found it.")

    result = await train_agent(model, RuleModel(), Page()).run("Find a direct train to Hamburg")

    recorded = [event for event in result.events if isinstance(event, ModelUsageRecordedEvent)]
    decisions = [event for event in recorded if event.purpose is UsagePurpose.DECISION]
    assert [event.model for event in decisions] == [ModelInfo("rules", provider="offline")] * 5
    assert sum(event.usage.input_tokens for event in recorded) == 5 * DECISION_TOKENS
    assert result.usage.input_tokens == 5 * DECISION_TOKENS


async def test_decisions_count_toward_the_token_budget():
    pilot = RuleModel()
    page = Page()
    limits = Limits(token_budget=2 * DECISION_TOKENS)

    result = await train_agent(planner(start()), pilot, page, limits=limits).run("Find a train")

    assert result.stop_reason is StopReason.TOKEN_BUDGET
    assert len(pilot.requests) == 2


async def test_a_denied_action_goes_to_the_planner():
    model = planner(start(), "I may not click.")
    pilot = RuleModel()
    page = Page()
    approvals = Approvals(rules=ApprovalRules(deny=[Browser.click]))

    await train_agent(model, pilot, page, approvals=approvals).run("Find a train")

    assert page.clicks == []
    assert len(pilot.requests) == 2
    text = report(model.requests[-1].messages)
    assert text.startswith("[autopilot] The last action did not succeed.")
    assert '- click {"ref": "search"} (denied): ' in text


async def test_an_action_without_effect_goes_to_the_planner():
    model = planner(start(), "The button is broken.")
    page = Page(broken=True)

    await train_agent(model, RuleModel(), page, limits=Limits(max_steps=12)).run("Find a train")

    assert page.clicks == ["search"]
    assert "led to the same action again" in report(model.requests[-1].messages)


async def test_an_unavailable_decision_model_leaves_the_task_to_the_planner(caplog):
    model = planner(start(), call(Browser.fill, text="Hamburg"), "Done by hand.")
    pilot = RuleModel(failures=1)
    page = Page()

    result = await train_agent(model, pilot, page).run("Find a train")

    assert result.text == "Done by hand."
    assert len(pilot.requests) == 1
    assert page.destination == "Hamburg"
    text = report(model.requests[1].messages)
    assert text.splitlines()[0] == "[autopilot] The decision model did not answer."
    assert text.endswith("Continue without it or give it a new task.")
    assert "status_code: 503" in caplog.text


async def test_an_answer_outside_the_options_counts_as_no_answer():
    def invent(name: str, question: DecisionQuestion, state: dict) -> DecisionAnswer:
        if isinstance(question, ChoiceQuestion):
            return ChoiceAnswer(choice="fly", confidence=1, probabilities={"fly": 1})
        return NoulAnswer(noul=0)

    model = planner(start(), "I will do it.")
    page = Page()

    await train_agent(model, RuleModel(invent), page).run("Find a train")

    assert page.clicks == [] and page.destination == ""
    assert "did not answer" in report(model.requests[-1].messages)


async def test_a_tool_error_in_next_action_reaches_the_planner():
    class BlindPilot(TrainPilot):
        @override
        async def next_action(self, task: Trip) -> ToolCall | HandOff | Done:
            raise ToolError("The page did not load.")

    model = planner(start(), "Try later.")
    page = Page()
    agent = Agent(model=model, plugins=[Browser(page), BlindPilot(RuleModel(), page)])

    await agent.run("Find a train")

    assert "[autopilot] The page did not load." in report(model.requests[-1].messages)


async def test_a_new_message_gives_the_planner_the_next_step():
    page = Page()
    model = planner(start(), "Stopping.")
    agent = train_agent(model, RuleModel(), page)

    async with agent.session() as session, session.stream("Find a train") as stream:
        async for event in stream:
            if isinstance(event, AutopilotDecisionEvent) and len(model.requests) == 1:
                await session.steer("Stop, take the bus")
        result = await stream.result()

    assert result.text == "Stopping."
    assert model.requests[-1].messages[-1].text == "Stop, take the bus"
    assert page.clicks == []


async def test_a_text_answer_ends_the_assignment():
    page = Page()
    model = planner(start(), "Which cookies?", call(Browser.click, ref="accept"), "Accepted.")
    pilot = RuleModel()

    async with train_agent(model, pilot, page).session() as session:
        await session.run("Find a train")
        asked = len(pilot.requests)
        await session.run("Accept them")

    assert page.clicks == ["search", "accept"]
    assert len(pilot.requests) == asked


async def test_the_last_step_summarizes_without_the_autopilot():
    model = planner(start(), "Got as far as the form.")
    pilot = RuleModel()
    page = Page()

    result = await train_agent(
        model, pilot, page, limits=Limits(max_steps=3, final_step=FinalStepPolicy.SUMMARIZE)
    ).run("Find a train")

    assert page.destination == "Hamburg"
    assert page.clicks == []
    assert result.text == "Got as far as the form."


async def test_typed_output_is_left_to_the_planner():
    class Train(BaseModel):
        name: str

    model = planner(start(), call(Browser.click, ref="accept"), '{"name": "ICE 705"}')

    result = await train_agent(model, RuleModel(), Page()).run("Find a train", output=Train)

    assert result.output == Train(name="ICE 705")


async def test_current_state_keeps_the_reports():
    model = planner(start(), call(Browser.click, ref="accept"), "Found it.")

    result = await train_agent(model, RuleModel(), Page(), context=CurrentState()).run(
        "Find a train"
    )

    assert result.text == "Found it."
    texts = [message.text for message in model.requests[-1].messages]
    assert sum(text.startswith("[autopilot]") for text in texts) == 2


async def test_typesafe_receives_the_state_and_questions_as_json():
    bodies: list[dict] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        bodies.append(body)
        answers = {"done": {"type": "noul", "noul": 1.0}}
        if "action" in body["questions"]:
            names = list(body["questions"]["action"]["criteria"])
            answers["action"] = {
                "type": "choice",
                "choice": names[0],
                "confidence": 1.0,
                "probabilities": {name: float(name == names[0]) for name in names},
            }
        usage = {"input_tokens": 12, "output_tokens": 1}
        return httpx2.Response(200, json={"model": "jev", "usage": usage, "answers": answers})

    transport = httpx2.MockTransport(respond)
    async with AsyncTypeSafeClient(
        api_key="offline", transport=transport, compression=False
    ) as client:
        provider = TypeSafeProvider(typesafe_client=client)
        pilot = TypeSafeModel("jev-latest", provider=provider)
        await train_agent(planner(start(), "Done."), pilot, Page()).run("Find a train")

    (body,) = bodies
    assert body["state"]["page"] == {"heading": "Search", "destination": ""}
    assert body["questions"]["action"]["criteria"] == {
        "fill in": "Enters the destination",
        "press Search": "Submits the form",
    }


async def test_a_path_the_state_does_not_have_is_logged_once(caplog):
    task = {**TASK, "done_when": "Does `page.titel` show one train? See `page.heading`."}
    model = planner(call("autopilot", **task), "Which cookies?")

    await train_agent(model, RuleModel(), Page()).run("Find a train")

    warnings = [record.getMessage() for record in caplog.records]
    assert warnings == ["Instructions point to `page.titel`, which the state does not have"]


def test_options_reject_a_repeated_name():
    options = Options()
    options.add("open details", None, Browser.click, ref="a")

    with pytest.raises(ConfigError, match="Two options are named 'open details'"):
        options.add("open details", None, Browser.click, ref="b")


def test_options_reject_arguments_the_tool_does_not_take():
    with pytest.raises(ValueError, match="ref"):
        Options().add("open details", None, Browser.click, element="a")  # ty: ignore


def test_an_unknown_option_is_not_found():
    with pytest.raises(NotFoundError, match="No option is named 'fly'"):
        Options()["fly"]


def test_an_autopilot_declares_its_task():
    class Aimless(Autopilot):
        pass

    with pytest.raises(DeclarationError, match=r"Aimless must declare its task"):
        Aimless(RuleModel())


def test_a_subclass_inherits_the_task_of_its_generic_base():
    class Pilot[TaskT: Trip](Autopilot[TaskT]):
        pass

    class Flight(Trip):
        gate: str

    class FlightPilot(Pilot[Flight]):
        pass

    assert FlightPilot(RuleModel())._task_type is Flight


def test_a_language_model_is_no_decision_model():
    with pytest.raises(ConfigError, match="requires a decision model"):
        TrainPilot("test", Page())


async def test_a_reopened_turn_continues_with_the_autopilot():
    page = Page()
    store = CrashingStore()

    def crash_on_the_form(name: str, question: DecisionQuestion, state: dict) -> DecisionAnswer:
        if state["page"]["destination"]:
            store.die()
        return decide_trip(name, question, state)

    first = train_agent(planner(start()), RuleModel(crash_on_the_form), page)
    async with first.session(id="trip", store=store) as session:
        await session.submit("Find a train")
        await asyncio.wait_for(store.died.wait(), WAIT_SECONDS)
    store.restart()
    page.heading = "Search"
    page.clicks.clear()
    model = planner("Which cookies?")
    pilot = RuleModel()

    async with train_agent(model, pilot, page).session(id="trip", store=store) as session:
        await finish(session)

    assert page.clicks == ["search"]
    assert pilot.requests[0].state["recent_actions"] == ["filled Hamburg"]
    assert report(model.requests[0].messages).startswith("[autopilot] Unsure on Cookies.")


async def test_next_action_may_act_without_asking_the_model():
    class RulePilot(TrainPilot):
        @override
        async def next_action(self, task: Trip) -> ToolCall | HandOff | Done:
            if self.page.destination:
                return Done("Filled in.")
            return ToolCall("fill", {"text": task.destination})

    model = planner(start(), "Filled in.")
    pilot = RuleModel()
    page = Page()

    await Agent(model=model, plugins=[Browser(page), RulePilot(pilot, page)]).run("Find a train")

    assert page.destination == "Hamburg"
    assert pilot.requests == []
    assert "[autopilot] Filled in." in report(model.requests[-1].messages)
