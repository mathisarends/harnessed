"""Run with: uv run --extra typesafe python -m examples.applications.26_autopilot

Pass --decision-model typesafe:jev-latest to ask Jev instead of the offline rules.
"""

import argparse
import asyncio
from dataclasses import dataclass, field
from typing import override

from pydantic import BaseModel, Field
from pydantic_ai import RequestUsage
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

from harnessed import Agent, Plugin, tool
from harnessed.experimental.autopilot import (
    Autopilot,
    AutopilotDecisionEvent,
    Done,
    HandOff,
    Options,
)
from harnessed.models import ToolCall, to_dict
from harnessed.testing import ScriptedModel, call


@dataclass
class Tab:
    """A simulated browser tab on the pages of a train operator."""

    heading: str = "Search"
    fields: dict[str, str] = field(default_factory=lambda: {"Destination": ""})

    def click(self, ref: str) -> None:
        self.heading = {"search": "Cookies", "accept": "Results", "ice": "ICE 705"}[ref]


class Browser(Plugin):
    def __init__(self, tab: Tab) -> None:
        super().__init__()
        self.tab = tab

    @tool(description="Click an element.")
    async def click(self, ref: str) -> str:
        self.tab.click(ref)
        return f"Clicked {ref}. The page now shows {self.tab.heading}."

    @tool(description="Fill a form field.")
    async def fill(self, name: str, text: str) -> str:
        self.tab.fields[name] = text
        return f"Filled {name}."


class Trip(BaseModel):
    goal: str = Field(description="The goal in one sentence.")
    destination: str
    done_when: str = Field(description="A yes/no question about `page` that is yes at the goal.")


class TrainPilot(Autopilot[Trip]):
    def __init__(self, model: str | DecisionModel, tab: Tab) -> None:
        super().__init__(model)
        self.tab = tab

    @override
    async def next_action(self, task: Trip) -> ToolCall | HandOff | Done:
        options = self.options(task)
        questions: dict[str, DecisionQuestion] = {"done": NoulQuestion(instructions=task.done_when)}
        if options.criteria:
            questions["action"] = ChoiceQuestion(
                instructions={
                    "question": "Which action brings `goal` closer?",
                    "focus": "Compare `page.fields` with `goal` first.",
                },
                criteria=options.criteria,
            )
        answers = await self.decide(
            state={
                "goal": task.goal,
                "page": {"heading": self.tab.heading, "fields": self.tab.fields},
            },
            questions=questions,
            recent_actions=[action.result for action in self.recent(3)],
        )
        if answers.nouls["done"].noul > 0.9:
            return Done(f"Reached the page {self.tab.heading!r}.")
        if not options.criteria:
            return HandOff(f"No known action on the page {self.tab.heading!r}.")
        action = answers.choices["action"]
        if action.probabilities[action.choice] < 0.8:
            return HandOff(f"Unsure between {', '.join(options.criteria)}.")
        return options[action.choice]

    def options(self, task: Trip) -> Options:
        options = Options()
        match self.tab.heading:
            case "Search":
                options.add(
                    "fill Destination",
                    {"what": "Enters the destination", "not_for": "A field that is filled"},
                    Browser.fill,
                    name="Destination",
                    text=task.destination,
                )
                options.add("press Search", "Submits the form", Browser.click, ref="search")
            case "Results":
                options.add("open ICE 705", "Direct, 1:42 h", Browser.click, ref="ice")
                options.add("search again", "Back to the form", Browser.click, ref="search")
        return options


class OfflineRules(DecisionModel):
    """Answers this example's questions without a network request."""

    model_name = "offline-rules"
    system = "offline"
    base_url = None

    @override
    async def decide(
        self, request: DecisionRequest, model_settings: DecisionModelSettings
    ) -> DecisionResponse:
        state = str(request.state)
        answers = {name: self.answer(item, state) for name, item in request.questions.items()}
        usage = RequestUsage(input_tokens=200)
        return DecisionResponse(answers=answers, model_name=self.model_name, usage=usage)

    def answer(self, question: DecisionQuestion, state: str) -> DecisionAnswer:
        if not isinstance(question, ChoiceQuestion):
            return NoulAnswer(noul=0.98 if "'heading': 'ICE" in state else 0.02)
        choice = "press Search" if "'Destination': 'Hamburg'" in state else "fill Destination"
        if choice not in question.criteria:
            choice = next(iter(question.criteria))
        return ChoiceAnswer(choice=choice, confidence=0.95, probabilities={choice: 0.95})


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--decision-model")
    decision_model = parser.parse_args().decision_model or OfflineRules()

    tab = Tab()
    planner = ScriptedModel(
        [
            call(
                "autopilot",
                goal="Open the direct train to Hamburg",
                destination="Hamburg",
                done_when="Does `page.heading` name one train?",
            ),
            call(Browser.click, ref="accept"),
            "ICE 705 runs directly to Hamburg.",
        ]
    )
    agent = Agent(model=planner, plugins=[Browser(tab), TrainPilot(decision_model, tab)])
    result = await agent.run("Find a direct train to Hamburg.")

    for event in result.events:
        if isinstance(event, AutopilotDecisionEvent):
            print(f"{event.model}: {to_dict(event.state['page'])} -> {to_dict(event.answers)}")
    for message in planner.requests[-1].messages:
        if message.text.startswith("[autopilot]"):
            print(message.text)
    print(f"{result.text} ({len(planner.requests)} planner requests)")


if __name__ == "__main__":
    asyncio.run(main())
