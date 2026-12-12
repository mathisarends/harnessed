"""Run with: uv run python -m examples.applications.25_decision_model

A decision model answers typed questions instead of writing text. It fills the
model slot like a language model: each step it picks a tool whose arguments are
closed choices, or the turn's output type. ``RuleDecisions`` is an offline
backend that answers from a rule. ``Agent(model="typesafe:jev-latest", ...)``
selects a hosted decision model with the ``harnessed[typesafe]`` extra.
"""

import asyncio
import re
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import Literal, override

from pydantic import BaseModel, Field, JsonValue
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

from harnessed import Agent, Plugin, hook, tool
from harnessed.errors import HandOffError
from harnessed.events import Message
from harnessed.hooks import Next, PreStep, StepDecision
from harnessed.models import UserMessage
from harnessed.models.pydantic_ai import PydanticAIModel

TARGET_LEVEL = 4
CONFIDENCE = 0.9


class Outcome(BaseModel):
    """Report how the attempt to reach the requested state ended."""

    reason: Literal["reached", "stuck"] = Field(description="Whether the lamp shows the goal now.")


class RuleDecisions(DecisionModel):
    """Answer each pick-one question with the first wanted option it offers."""

    def __init__(self, wanted: Callable[[str], Sequence[str]]) -> None:
        self._wanted = wanted
        super().__init__()

    @property
    @override
    def model_name(self) -> str:
        return "rule-decisions"

    @property
    @override
    def system(self) -> str:
        return "example"

    @property
    @override
    def base_url(self) -> str:
        return "example://decisions"

    @override
    async def decide(
        self, request: DecisionRequest, model_settings: DecisionModelSettings
    ) -> DecisionResponse:
        del model_settings
        wanted = self._wanted(_judged_text(request.state))
        answers: dict[str, DecisionAnswer] = {}
        for name, question in request.questions.items():
            if isinstance(question, ChoiceQuestion):
                answers[name] = _choose(question, wanted)
            else:
                answers[name] = NoulAnswer(noul=0.5)
        return DecisionResponse(answers=answers, model_name=self.model_name)


def _judged_text(state: JsonValue) -> str:
    """The text a step asks about: alone, or beside the history that came before it."""
    if isinstance(state, dict):
        return str(state["text"])
    return str(state)


def _choose(question: ChoiceQuestion, wanted: Sequence[str]) -> ChoiceAnswer:
    options = list(question.criteria)
    choice = next((option for option in wanted if option in options), options[0])
    others = max(1, len(options) - 1)
    probabilities = {
        option: CONFIDENCE if option == choice else (1 - CONFIDENCE) / others for option in options
    }
    return ChoiceAnswer(choice=choice, confidence=CONFIDENCE, probabilities=probabilities)


def toward_target(text: str) -> Sequence[str]:
    shown = re.search(r"level (\d)", text)
    if shown is not None and int(shown.group(1)) < TARGET_LEVEL:
        return ("dim", "up")
    return ("final_answer", "reached")


class Lamp(Plugin):
    """A lamp whose only tool takes a closed choice, which a decision model can fill."""

    def __init__(self, levels: dict[str, int]) -> None:
        super().__init__()
        self.levels = levels

    @tool
    def dim(self, direction: Literal["up", "down"]) -> str:
        """Change the brightness of the lamp by one level."""
        self.levels["lamp"] += 1 if direction == "up" else -1
        return f"dimmed {direction}"

    @hook(PreStep)
    async def show_level(self, event: PreStep, next_: Next[StepDecision]) -> StepDecision:
        """Show the current state before each step.

        A decision model judges the latest user message. A tool it has called is
        offered again only after a new one, so a repeated tool needs this.
        """
        del event
        decision = await next_()
        shown = UserMessage(f"The lamp is at level {self.levels['lamp']} of 5.")
        return replace(decision, messages=(*decision.messages, shown))


class Labels(Plugin):
    @tool
    def rename(self, name: str) -> str:
        """Give the lamp a new name."""
        return f"renamed to {name}"


async def main() -> None:
    levels = {"lamp": 2}
    agent = Agent(
        model=PydanticAIModel(RuleDecisions(toward_target)),
        instructions="Bring the lamp to the state the user describes, one change at a time.",
        plugins=[Lamp(levels)],
    )
    async with agent.session() as session:
        result = await session.run(f"The lamp is at level {TARGET_LEVEL}", output=Outcome)
    replies = [
        event.message for event in result.events if isinstance(event, Message.AssistantEvent)
    ]
    calls = [call.name for reply in replies for call in reply.tool_calls]
    print(f"Calls: {', '.join(calls)}")
    print(f"Outcome: {result.output.reason}, lamp at level {levels['lamp']}")
    first = replies[0].provider_state
    assert first is not None
    route = first.data["provider_details"]["route"]
    print(f"First pick: {route['choice']} with probability {route['probabilities']['dim']:.2f}")

    # Free text is not a closed choice: the model picks the tool and hands the step off.
    renamer = Agent(
        model=PydanticAIModel(RuleDecisions(lambda _text: ("rename",))), plugins=[Labels()]
    )
    async with renamer.session() as session:
        try:
            await session.run("Call the lamp 'desk'", output=Outcome)
        except HandOffError as error:
            print(f"Handed off: {error} (route {error.route!r})")


if __name__ == "__main__":
    asyncio.run(main())
