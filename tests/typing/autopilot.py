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
    OptionAnswer,
    Options,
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
        options = Options()
        options.add("archive", {"what": "Done"}, Mails.move, mail_id=1, folder="Archive")
        options.add("archive", None, Mails.move, mail_id=1)  # ty: ignore[missing-argument]
        options.add("archive", None, Mails.move, mail_id="1", folder="")  # ty: ignore[invalid-argument-type]

        urgent, folder = await self.decide(
            state={"rule": task.rule},
            questions=(Noul("Is it urgent?"), options.choice("Which folder?")),
            recent_actions=[action.result for action in self.recent(3)],
        )
        assert_type(urgent, NoulAnswer)
        assert_type(urgent.noul, float)
        assert_type(folder, OptionAnswer)
        assert_type(folder.probability, float)
        assert_type(folder.call, ToolCall)
        _ = urgent.probability  # ty: ignore[missing-attribute]

        priority = await self.decide(task, Choice("How urgent?", dict.fromkeys(Priority)))
        assert_type(priority, ChoiceAnswer[Priority])
        assert_type(priority.choice, Priority)
        _ = priority.call  # ty: ignore[missing-attribute]

        three = await self.decide(
            task, (Noul("Is it urgent?"), Score("How angry?", ["calm", "furious"]), Noul("New?"))
        )
        assert_type(three, tuple[NoulAnswer, ScoreAnswer, NoulAnswer])
        four = await self.decide(
            task, (Noul("A?"), Noul("B?"), options.choice("C?"), Score("D?", ["low", "high"]))
        )
        assert_type(four, tuple[NoulAnswer, NoulAnswer, OptionAnswer, ScoreAnswer])
        several = await self.decide(task, [Noul(topic) for topic in ("money", "travel")])
        assert_type(several, tuple[NoulAnswer, ...])
        await self.decide(task, "Is it urgent?")  # ty: ignore[no-matching-overload]
        assert_type(self.call(Mails.move, mail_id=1, folder="Archive"), ToolCall)
        self.call(Mails.move, mail_id=1)  # ty: ignore[missing-argument]
        self.call(Mails.move, mail_id="1", folder="Archive")  # ty: ignore[invalid-argument-type]
        return folder.call
