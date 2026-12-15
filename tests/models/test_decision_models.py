from collections.abc import Callable, Mapping, Sequence
from typing import Annotated, Literal

import pytest
from pydantic import BaseModel, Field, field_validator

pytest.importorskip("pydantic_ai")

from pydantic_ai import RequestUsage
from pydantic_ai.models.decision import (
    ChoiceAnswer,
    ChoiceQuestion,
    DecisionAnswer,
    DecisionModel,
    DecisionModelSettings,
    DecisionRequest,
    DecisionResponse,
    NoulAnswer,
)

from harnessed import (
    Agent,
    CurrentState,
    FinalStepPolicy,
    Limits,
    Plugin,
    RunResult,
    hook,
    tool,
)
from harnessed.errors import ConfigError, HandOffError, OutputUnavailable, OutputValidationError
from harnessed.events import Message, Model
from harnessed.hooks import Next, PreStep, StepDecision
from harnessed.models import GenerationSettings, StopReason, ToolCall, UserMessage
from harnessed.models.pydantic_ai import PydanticAIModel
from harnessed.plugins import BudgetHints
from harnessed.sessions import TokenBudget
from harnessed.tools import ToolParameter
from tests._skills import SKILL_TOOLS

INSTRUCTIONS = "Bring the page to the state the user describes, one move at a time."
FEEDBACK = "Invalid structured answer. Correct these fields: answer: value_error"


class ScriptedDecisions(DecisionModel):
    """A decision backend that picks the first wanted option each question offers."""

    def __init__(
        self,
        wanted: Callable[[], Sequence[str]],
        *,
        confidence: float = 0.9,
        input_tokens: int = 11,
    ) -> None:
        self._wanted = wanted
        self._confidence = confidence
        self._input_tokens = input_tokens
        self.requests: list[DecisionRequest] = []
        super().__init__()

    @property
    def model_name(self) -> str:
        return "scripted-decisions"

    @property
    def system(self) -> str:
        return "fixture"

    @property
    def base_url(self) -> str:
        return "fixture://decisions"

    async def decide(
        self, request: DecisionRequest, model_settings: DecisionModelSettings
    ) -> DecisionResponse:
        del model_settings
        self.requests.append(request)
        answers: dict[str, DecisionAnswer] = {}
        for name, question in request.questions.items():
            if isinstance(question, ChoiceQuestion):
                answers[name] = self._choose(question)
            else:
                answers[name] = NoulAnswer(noul=0.1)
        usage = RequestUsage(input_tokens=self._input_tokens)
        return DecisionResponse(answers=answers, model_name=self.model_name, usage=usage)

    def _choose(self, question: ChoiceQuestion) -> ChoiceAnswer:
        options = list(question.criteria)
        choice = next((option for option in self._wanted() if option in options), options[0])
        others = max(1, len(options) - 1)
        probabilities = {
            option: self._confidence if option == choice else (1 - self._confidence) / others
            for option in options
        }
        return ChoiceAnswer(choice=choice, confidence=self._confidence, probabilities=probabilities)

    def routes(self, request: int) -> list[str]:
        """The routes one request offered besides the skill tools, in the question's order."""
        question = self.requests[request].questions["route"]
        assert isinstance(question, ChoiceQuestion)
        return [route for route in question.criteria if route not in SKILL_TOOLS]


class Arrival(BaseModel):
    """How the attempt to reach the goal ended."""

    reason: Literal["reached", "stuck"] = Field(description="Whether the page shows the goal now.")


class Undescribed(BaseModel):
    reason: Literal["reached", "stuck"]


class Verdict(BaseModel):
    """Whether the page shows the goal."""

    answer: Literal["invalid", "valid"] = Field(description="Does the page show the goal?")

    @field_validator("answer")
    @classmethod
    def reject_invalid(cls, value: str) -> str:
        if value == "invalid":
            raise ValueError("The application rejects this verdict")
        return value


class Page(Plugin):
    def __init__(self, state: dict[str, str]) -> None:
        super().__init__()
        self.state = state

    @tool
    def click(self, target: Literal["search", "reset"]) -> str:
        """Click a control of the page."""
        self.state["clicked"] = target
        return f"clicked {target}"

    @tool
    def choose_city(self, city: Literal["Oslo", "Bergen"]) -> str:
        """Enter the destination city."""
        self.state["city"] = city
        return f"city is {city}"


class Notes(Plugin):
    @tool
    def note(self, text: str) -> str:
        """Write a free-form note."""
        return f"noted {text}"


class Pager(Plugin):
    """A page that is shown to the model before each step when ``shown`` is set."""

    def __init__(self, pages: dict[str, int], *, shown: bool) -> None:
        super().__init__()
        self.pages = pages
        self.shown = shown

    @tool
    def click(self, target: Literal["next", "back"]) -> str:
        """Click a control of the page."""
        self.pages["current"] += 1 if target == "next" else -1
        return f"clicked {target}"

    @tool
    def reload(self) -> str:
        """Load the page again."""
        return "reloaded"

    @hook(PreStep)
    async def show_page(self, event: PreStep, next_: Next[StepDecision]) -> StepDecision:
        decision = await next_()
        if self.shown:
            page = UserMessage(f"Page {self.pages['current']} of 3 is shown.")
            event.session.observe(page, source="page")
        return decision


class Form(Plugin):
    """A form whose controls are known only while the turn runs."""

    def __init__(self, controls: dict[str, str]) -> None:
        super().__init__()
        self.controls = controls

    def pressable(self) -> Mapping[str, str]:
        return self.controls

    @tool
    def press(self, control: Annotated[str, ToolParameter(choices=pressable)]) -> str:
        """Press a control of the form."""
        self.controls.pop(control)
        return f"pressed {control}"


def _toward_results(state: dict[str, str]) -> Callable[[], Sequence[str]]:
    def wanted() -> Sequence[str]:
        if "city" not in state:
            return ("choose_city", "Oslo")
        if "clicked" not in state:
            return ("click", "search")
        return ("final_answer", "reached")

    return wanted


def _toward_last_page(pages: dict[str, int]) -> Callable[[], Sequence[str]]:
    def wanted() -> Sequence[str]:
        if pages["current"] < 3:
            return ("click", "next")
        return ("final_answer", "reached")

    return wanted


def _until_corrected(requests: list[DecisionRequest]) -> Sequence[str]:
    """Answer invalid until the latest request shows the validation feedback."""
    corrected = FEEDBACK in str(requests[-1].state)
    return ("final_answer", "valid" if corrected else "invalid")


def _calls(result: RunResult[Arrival]) -> list[ToolCall]:
    return [
        call
        for event in result.events
        if isinstance(event, Message.AssistantEvent)
        for call in event.message.tool_calls
    ]


async def test_decision_model_reaches_a_typed_result_through_closed_tools() -> None:
    state: dict[str, str] = {}
    backend = ScriptedDecisions(_toward_results(state))
    agent = Agent(model=PydanticAIModel(backend), instructions=INSTRUCTIONS, plugins=[Page(state)])

    async with agent.session() as session:
        result = await session.run("Flight results for Oslo are listed", output=Arrival)

    assert result.output == Arrival(reason="reached")
    assert state == {"city": "Oslo", "clicked": "search"}
    assert [(call.name, dict(call.arguments)) for call in _calls(result)] == [
        ("choose_city", {"city": "Oslo"}),
        ("click", {"target": "search"}),
        ("final_answer", {"reason": "reached"}),
    ]
    requested = [event for event in result.events if isinstance(event, Model.RequestedEvent)]
    assert [event.model.name for event in requested] == ["scripted-decisions"] * 3
    assert result.usage.input_tokens == 33


async def test_decision_model_picks_among_the_choices_a_plugin_offers_right_now() -> None:
    controls = {"e7": "The search button below the form.", "e9": "Clears every field of the form."}
    offered = dict(controls)
    decisions = ScriptedDecisions(
        lambda: ("press", "e9") if "e9" in controls else ("final_answer", "reached")
    )
    agent = Agent(model=PydanticAIModel(decisions), plugins=[Form(controls)])

    async with agent.session() as session:
        result = await session.run("The form is empty", output=Arrival)

    question = decisions.requests[0].questions["press.control"]
    assert isinstance(question, ChoiceQuestion)
    assert question.criteria == offered
    first = _calls(result)[0]
    assert (first.name, dict(first.arguments)) == ("press", {"control": "e9"})
    assert controls == {"e7": "The search button below the form."}
    assert result.output == Arrival(reason="reached")


async def test_system_prompt_frames_the_questions_as_instructions() -> None:
    state: dict[str, str] = {}
    backend = ScriptedDecisions(_toward_results(state))
    agent = Agent(model=PydanticAIModel(backend), instructions=INSTRUCTIONS, plugins=[Page(state)])

    async with agent.session() as session:
        await session.run("Flight results for Oslo are listed", output=Arrival)

    first = backend.requests[0]
    # With the system prompt taken as instructions, only the user message is left to judge.
    assert first.state == "Flight results for Oslo are listed"
    route = first.questions["route"]
    assert isinstance(route, ChoiceQuestion)
    # The wording and key of the framing are PydanticAI's; only its content is ours.
    assert isinstance(route.instructions, dict)
    assert INSTRUCTIONS in route.instructions.values()


async def test_output_docstring_describes_the_output_route() -> None:
    state: dict[str, str] = {}
    backend = ScriptedDecisions(_toward_results(state))

    async with Agent(model=PydanticAIModel(backend), plugins=[Page(state)]).session() as session:
        await session.run("Flight results for Oslo are listed", output=Arrival)

    route = backend.requests[0].questions["route"]
    assert isinstance(route, ChoiceQuestion)
    criteria = {name: text for name, text in route.criteria.items() if name not in SKILL_TOOLS}
    assert criteria == {
        "final_answer": "How the attempt to reach the goal ended.",
        "click": "Click a control of the page.",
        "choose_city": "Enter the destination city.",
    }


async def test_instructions_describe_an_output_type_without_a_docstring() -> None:
    state: dict[str, str] = {}
    backend = ScriptedDecisions(_toward_results(state))
    agent = Agent(model=PydanticAIModel(backend), instructions=INSTRUCTIONS, plugins=[Page(state)])

    async with agent.session() as session:
        result = await session.run("Flight results for Oslo are listed", output=Undescribed)

    route = backend.requests[0].questions["route"]
    assert isinstance(route, ChoiceQuestion)
    assert route.criteria["final_answer"] == INSTRUCTIONS
    assert result.output == Undescribed(reason="reached")


async def test_turn_without_an_output_type_names_what_to_change() -> None:
    backend = ScriptedDecisions(lambda: ("click",))

    async with Agent(model=PydanticAIModel(backend), plugins=[Page({})]).session() as session:
        with pytest.raises(ConfigError, match=r"writes no text.*output=\.\.\."):
            await session.run("Flight results for Oslo are listed")

    assert backend.requests == []


async def test_pick_with_free_text_arguments_is_handed_off() -> None:
    backend = ScriptedDecisions(lambda: ("note",))

    async with Agent(model=PydanticAIModel(backend), plugins=[Notes()]).session() as session:
        with pytest.raises(HandOffError, match="cannot fill its arguments") as raised:
            await session.run("Write down that the results are listed", output=Arrival)

    assert raised.value.route == "note"
    assert raised.value.probability == pytest.approx(0.9)


async def test_pick_below_the_route_threshold_is_handed_off() -> None:
    backend = ScriptedDecisions(lambda: ("click", "search"), confidence=0.5)
    settings = GenerationSettings(provider_options={"decision_route_threshold": 0.8})
    model = PydanticAIModel(backend, settings=settings)

    async with Agent(model=model, plugins=[Page({})]).session() as session:
        with pytest.raises(HandOffError, match=r"below the route threshold 0\.80") as raised:
            await session.run("Flight results for Oslo are listed", output=Arrival)

    assert raised.value.route == "click"
    assert raised.value.probability == pytest.approx(0.5)


async def test_page_shown_before_each_step_offers_a_called_tool_again() -> None:
    pages = {"current": 1}
    backend = ScriptedDecisions(_toward_last_page(pages))
    agent = Agent(
        model=PydanticAIModel(backend),
        instructions=INSTRUCTIONS,
        plugins=[Pager(pages, shown=True)],
    )

    async with agent.session() as session:
        result = await session.run("Page 3 is shown", output=Arrival)

    assert result.output == Arrival(reason="reached")
    assert pages == {"current": 3}
    assert [call.name for call in _calls(result)] == ["click", "click", "final_answer"]
    second = backend.requests[1].state
    assert isinstance(second, dict)
    assert second["text"] == "Page 2 of 3 is shown."


async def test_called_tool_is_not_offered_again_within_one_user_message() -> None:
    pages = {"current": 1}
    backend = ScriptedDecisions(_toward_last_page(pages))
    agent = Agent(
        model=PydanticAIModel(backend),
        instructions=INSTRUCTIONS,
        plugins=[Pager(pages, shown=False)],
    )

    async with agent.session() as session:
        await session.run("Page 3 is shown", output=Arrival, max_steps=2)

    assert backend.routes(0) == ["final_answer", "click", "reload"]
    assert backend.routes(1) == ["final_answer", "reload"]


async def test_current_state_keeps_the_goal_beside_each_new_page() -> None:
    pages = {"current": 1}
    backend = ScriptedDecisions(_toward_last_page(pages))
    agent = Agent(
        model=PydanticAIModel(backend),
        instructions=INSTRUCTIONS,
        context=CurrentState(),
        plugins=[Pager(pages, shown=True)],
    )
    result = await agent.run("Reach the last page", output=Arrival)

    assert result.output == Arrival(reason="reached")
    assert [request.state for request in backend.requests] == [
        {"history": [{"user": "Reach the last page"}], "text": f"Page {number} of 3 is shown."}
        for number in (1, 2, 3)
    ]


@pytest.mark.parametrize(
    ("summarize_at", "spent"),
    [(0.95, 95_000), (0.5, 49_990)],
    ids=["threshold", "next-request-reaches-reserve"],
)
async def test_token_reserve_ends_the_turn_of_a_model_that_writes_no_text(
    summarize_at: float, spent: int
) -> None:
    pages = {"current": 1}
    backend = ScriptedDecisions(_toward_last_page(pages), input_tokens=spent)
    model = PydanticAIModel(backend)
    agent = Agent(
        model=model,
        limits=Limits(token_budget=100_000),
        plugins=[Pager(pages, shown=False), BudgetHints(warn_at=0.4, summarize_at=summarize_at)],
    )

    async with agent.session() as session:
        result = await session.run("Page 3 is shown", output=Arrival)
        assert session.token_budget == TokenBudget(100_000, spent, 0)

    assert not model.info.supports_text_output
    assert (result.stop_reason, result.completed) == (StopReason.TOKEN_BUDGET, False)
    assert len(backend.requests) == 1
    assert [call.name for call in _calls(result)] == ["click"]
    assert pages == {"current": 2}
    with pytest.raises(OutputUnavailable):
        result.require_output()


async def test_reserved_final_step_ends_the_turn_of_a_model_that_writes_no_text() -> None:
    pages = {"current": 1}
    backend = ScriptedDecisions(_toward_last_page(pages))
    limits = Limits(max_steps=2, final_step=FinalStepPolicy.SUMMARIZE)
    agent = Agent(
        model=PydanticAIModel(backend), limits=limits, plugins=[Pager(pages, shown=False)]
    )

    result = await agent.run("Page 3 is shown", output=Arrival)

    assert (result.stop_reason, result.completed) == (StopReason.MAX_STEPS, False)
    assert len(backend.requests) == 1
    assert [call.name for call in _calls(result)] == ["click"]
    with pytest.raises(OutputUnavailable):
        result.require_output()


async def test_current_state_shows_the_rejected_answer_to_its_correction() -> None:
    pages = {"current": 1}
    backend = ScriptedDecisions(lambda: _until_corrected(backend.requests))
    agent = Agent(
        model=PydanticAIModel(backend),
        context=CurrentState(),
        plugins=[Pager(pages, shown=True)],
    )

    async with agent.session() as session:
        first = await session.run("Show the goal", output=Verdict)
        pages["current"] = 2
        second = await session.run("Show it again", output=Verdict)

    assert first.output == second.output == Verdict(answer="valid")
    attempts = [
        event.attempt
        for event in (*first.events, *second.events)
        if isinstance(event, Model.RequestedEvent)
    ]
    assert attempts == [1, 2, 1, 2]
    rejected = [
        {"tool_call": {"name": "final_answer", "args": {"answer": "invalid"}}},
        {"tool_return": {"name": "final_answer", "content": f'{{"error":"{FEEDBACK}"}}'}},
    ]
    assert [request.state for request in backend.requests] == [
        {"history": [{"user": "Show the goal"}], "text": "Page 1 of 3 is shown."},
        {"history": [{"user": "Show the goal"}, *rejected], "text": "Page 1 of 3 is shown."},
        {"history": [{"user": "Show it again"}], "text": "Page 2 of 3 is shown."},
        {"history": [{"user": "Show it again"}, *rejected], "text": "Page 2 of 3 is shown."},
    ]


@pytest.mark.parametrize("past_steps", [0, 1])
async def test_each_correction_shows_only_the_latest_rejected_answer(past_steps: int) -> None:
    backend = ScriptedDecisions(lambda: ("final_answer", "invalid"))
    agent = Agent(
        model=PydanticAIModel(backend),
        context=CurrentState(past_steps=past_steps),
        plugins=[Pager({"current": 1}, shown=True)],
    )

    with pytest.raises(OutputValidationError, match="retry limit"):
        await agent.run("Show the goal", output=Verdict)

    states = [str(request.state) for request in backend.requests]
    assert [state.count(FEEDBACK) for state in states] == [0, 1, 1]
    assert all(state.count("Page 1 of 3 is shown.") == 1 for state in states)


async def test_confidence_stays_with_the_recorded_assistant_message() -> None:
    state: dict[str, str] = {}
    backend = ScriptedDecisions(_toward_results(state))

    async with Agent(model=PydanticAIModel(backend), plugins=[Page(state)]).session() as session:
        result = await session.run("Flight results for Oslo are listed", output=Arrival)

    first = next(event for event in result.events if isinstance(event, Message.AssistantEvent))
    provider_state = first.message.provider_state
    assert provider_state is not None
    assert provider_state.model == "scripted-decisions"
    details = provider_state.data["provider_details"]
    assert details["route"]["choice"] == "choose_city"
    assert details["route"]["probabilities"]["choose_city"] == pytest.approx(0.9)


async def test_later_turn_judges_its_own_message() -> None:
    state: dict[str, str] = {}
    backend = ScriptedDecisions(_toward_results(state))
    agent = Agent(model=PydanticAIModel(backend), instructions=INSTRUCTIONS, plugins=[Page(state)])

    async with agent.session() as session:
        await session.run("Flight results for Oslo are listed", output=Arrival)
        decided = len(backend.requests)
        result = await session.run("Are the results still listed?", output=Arrival)

    later = backend.requests[decided].state
    assert isinstance(later, dict)
    assert later["text"] == "Are the results still listed?"
    assert result.output == Arrival(reason="reached")


def test_missing_typesafe_integration_names_its_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    import builtins

    original = builtins.__import__

    def missing(name: str, *args: object, **kwargs: object) -> object:
        if name.startswith("pydantic_ai"):
            raise ImportError("not installed")
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", missing)
    with pytest.raises(ConfigError, match=r"harnessed\[typesafe\]"):
        PydanticAIModel("typesafe:jev-latest")
