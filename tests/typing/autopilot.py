from typing import assert_type, override

from pydantic import BaseModel
from pydantic_ai.models.decision import ChoiceAnswer, ChoiceQuestion, NoulAnswer, NoulQuestion

from harnessed import Plugin, tool
from harnessed.experimental.autopilot import Autopilot, Done, HandOff, Options, PastAction
from harnessed.models import ToolCall


class Browser(Plugin):
    @tool(description="Click an element.")
    async def click(self, ref: str, *, double: bool = False) -> str:
        return f"{ref} {double}"


class Trip(BaseModel):
    goal: str


class TripPilot(Autopilot[Trip]):
    @override
    async def next_action(self, task: Trip) -> ToolCall | HandOff | Done:
        assert_type(self.recent(3), tuple[PastAction, ...])
        options = Options()
        options.add("open", {"what": "Opens the page"}, Browser.click, ref="a", double=True)
        options.add("open", None, Browser.click)  # ty: ignore[missing-argument]
        options.add("open", None, Browser.click, ref=1)  # ty: ignore[invalid-argument-type]
        answers = await self.decide(
            {"goal": task.goal},
            {"done": NoulQuestion(), "action": ChoiceQuestion(criteria=options.criteria)},
            recent_actions=[action.result for action in self.recent(3)],
        )
        assert_type(answers.nouls["done"], NoulAnswer)
        assert_type(answers.choices["action"], ChoiceAnswer)
        assert_type(options[answers.choices["action"].choice], ToolCall)
        await self.decide(task, {"done": NoulQuestion()})
        return Done("Arrived.")
