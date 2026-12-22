from enum import StrEnum
from typing import assert_type, override

from pydantic import BaseModel

from harnessed import Plugin, tool
from harnessed.experimental.autopilot import (
    Autopilot,
    Choice,
    ChoiceAnswer,
    Done,
    HandOff,
    Noul,
    NoulAnswer,
    PastAction,
    Score,
    ScoreAnswer,
)
from harnessed.models import ToolCall


class Mails(Plugin):
    @tool(description="Move a mail to a folder.")
    async def move(self, mail_id: int, *, folder: str) -> str:
        return f"{mail_id} {folder}"


class Sorting(BaseModel):
    rule: str


class Priority(StrEnum):
    HIGH = "high"
    LOW = "low"


class MailSorter(Autopilot[Sorting]):
    @override
    async def next_action(self, task: Sorting) -> ToolCall | HandOff | Done:
        assert_type(self.recent(3), tuple[PastAction, ...])
        folders = {"Archive": {"what": "Done"}, "Finance": None}

        urgent, folder = await self.decide(
            state={"rule": task.rule},
            questions=(Noul("Is it urgent?", true="Today"), Choice("Which folder?", folders)),
            recent_actions=[action.result for action in self.recent(3)],
        )
        assert_type(urgent, NoulAnswer)
        assert_type(urgent.noul, float)
        assert_type(folder, ChoiceAnswer[str])
        assert_type(folder.probability, float)
        _ = urgent.probability  # ty: ignore[missing-attribute]

        priority = await self.decide(task, Choice("How urgent?", dict.fromkeys(Priority)))
        assert_type(priority, ChoiceAnswer[Priority])
        assert_type(priority.choice, Priority)

        three = await self.decide(
            task, (Noul("Is it urgent?"), Score("How angry?", ["calm", "furious"]), Noul("New?"))
        )
        assert_type(three, tuple[NoulAnswer, ScoreAnswer, NoulAnswer])
        four = await self.decide(
            task, (Noul("A?"), Noul("B?"), Choice("C?", folders), Score("D?", ["low", "high"]))
        )
        assert_type(four, tuple[NoulAnswer, NoulAnswer, ChoiceAnswer[str], ScoreAnswer])
        several = await self.decide(task, [Noul(topic) for topic in ("money", "travel")])
        assert_type(several, tuple[NoulAnswer, ...])
        Noul({"question": {1, 2}})  # ty: ignore[invalid-argument-type]
        await self.decide(task, "Is it urgent?")  # ty: ignore[no-matching-overload]
        assert_type(self.call(Mails.move, mail_id=1, folder="Archive"), ToolCall)
        self.call(Mails.move, mail_id=1)  # ty: ignore[missing-argument]
        self.call(Mails.move, mail_id="1", folder="Archive")  # ty: ignore[invalid-argument-type]
        return self.call(Mails.move, mail_id=1, folder=folder.choice)
