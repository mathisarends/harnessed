import asyncio
import json
from collections.abc import Callable, Collection, Sequence
from enum import StrEnum
from typing import override

import httpx2
import pytest
from pydantic import BaseModel, Field
from pydantic_ai import ModelHTTPError, RequestUsage
from pydantic_ai.models import decision as native
from pydantic_ai.models.typesafe import TypeSafeModel
from pydantic_ai.providers.typesafe import TypeSafeProvider
from typesafe_sdk import AsyncTypeSafeClient

from harnessed import (
    Agent,
    ApprovalRules,
    Approvals,
    AutoReview,
    CurrentState,
    FinalStepPolicy,
    Limits,
    Plugin,
    ToolError,
    tool,
)
from harnessed.errors import ConfigError, DeclarationError
from harnessed.events import ModelUsageRecordedEvent
from harnessed.experimental.autopilot import (
    Autopilot,
    AutopilotDecisionEvent,
    Choice,
    Done,
    HandOff,
    Noul,
    NoulAnswer,
    NoulCriteria,
    Options,
    Question,
    Score,
    ScoreAnswer,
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


class Mail(BaseModel):
    id: int
    subject: str
    text: str


INVOICE = Mail(id=1, subject="Invoice", text="Please find the invoice attached.")
NEWSLETTER = Mail(id=2, subject="Newsletter", text="What is new in March.")
UNCLEAR = Mail(id=3, subject="Hello", text="Did you see this?")
CONTRACT = Mail(id=4, subject="Contract", text="The signed contract is attached.")
MAILS = (INVOICE, NEWSLETTER, UNCLEAR, CONTRACT)
FOLDERS = {"Finance": {"what": "Invoices and contracts"}, "Archive": None}


class Inbox:
    def __init__(self, mails: Sequence[Mail] = MAILS, *, stuck: bool = False) -> None:
        self.mails = list(mails)
        self.moved: list[tuple[int, str]] = []
        self.stuck = stuck

    def move(self, mail_id: int, folder: str) -> None:
        self.moved.append((mail_id, folder))
        if not self.stuck:
            self.mails = [mail for mail in self.mails if mail.id != mail_id]


class Mails(Plugin):
    def __init__(self, inbox: Inbox) -> None:
        super().__init__()
        self.inbox = inbox

    @tool(description="Move a mail to a folder.")
    async def move(self, mail_id: int, folder: str) -> str:
        self.inbox.move(mail_id, folder)
        return f"moved {mail_id} to {folder}"


class Sorting(BaseModel):
    rule: str = Field(description="How to sort the inbox.")
    urgent_when: str = "Does `mail.text` need an answer today?"


class Situation(BaseModel):
    rule: str
    mail: Mail


class MailSorter(Autopilot[Sorting]):
    def __init__(self, model: native.DecisionModel, inbox: Inbox) -> None:
        super().__init__(model)
        self.inbox = inbox

    @override
    async def next_action(self, task: Sorting) -> ToolCall | HandOff | Done:
        if not self.inbox.mails:
            return Done("The inbox is empty.")
        mail = self.inbox.mails[0]
        options = Options()
        for name, criteria in FOLDERS.items():
            options.add(name, criteria, Mails.move, mail_id=mail.id, folder=name)
        urgent, folder = await self.decide(
            state=Situation(rule=task.rule, mail=mail),
            questions=(
                Noul(task.urgent_when),
                options.choice({"question": "Which folder fits `mail`?"}),
            ),
            recent_actions=[action.result for action in self.recent(3)],
        )
        if urgent.noul > 0.5:
            return HandOff(f"{mail.subject} needs an answer today.")
        if folder.probability < 0.8:
            return HandOff(f"No folder clearly fits {mail.subject}.")
        return folder.call


type Rule = Callable[[native.DecisionQuestion, dict], native.DecisionAnswer]


def sort_mail(question: native.DecisionQuestion, state: dict) -> native.DecisionAnswer:
    if not isinstance(question, native.ChoiceQuestion):
        return native.NoulAnswer(noul=0.03)
    subject = state["mail"]["subject"]
    choice = "Finance" if subject in {"Invoice", "Contract"} else "Archive"
    probability = 0.5 if subject == "Hello" and subject not in state["rule"] else 0.95
    probabilities = dict.fromkeys(question.criteria, 1 - probability) | {choice: probability}
    return native.ChoiceAnswer(choice=choice, confidence=0.9, probabilities=probabilities)


class RuleModel(native.DecisionModel):
    def __init__(self, rule: Rule = sort_mail, *, failures: Collection[int] = ()) -> None:
        super().__init__()
        self.rule = rule
        self.failures = failures
        self.requests: list[native.DecisionRequest] = []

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
        self, request: native.DecisionRequest, model_settings: native.DecisionModelSettings
    ) -> native.DecisionResponse:
        self.requests.append(request)
        if len(self.requests) in self.failures:
            raise ModelHTTPError(503, "rules")
        assert isinstance(request.state, dict)
        answers = {
            name: self.rule(question, request.state) for name, question in request.questions.items()
        }
        usage = RequestUsage(input_tokens=DECISION_TOKENS)
        return native.DecisionResponse(answers=answers, model_name="rules-1", usage=usage)


RULE = "Invoices and contracts go to Finance"
SORT = "Sort my inbox"


def start(**task: str) -> object:
    return call("autopilot", rule=RULE, **task)


def move_invoice() -> object:
    return call(Mails.move, mail_id=INVOICE.id, folder="Finance")


def move_unclear() -> object:
    return call(Mails.move, mail_id=UNCLEAR.id, folder="Archive")


def planner(*responses) -> ScriptedModel:
    return ScriptedModel(responses, info=PLANNER)


def mail_agent(model: ScriptedModel, pilot: native.DecisionModel, inbox: Inbox, **options) -> Agent:
    return Agent(model=model, plugins=[Mails(inbox), MailSorter(pilot, inbox)], **options)


def report(messages: tuple[Message, ...]) -> str:
    return next(m.text for m in reversed(messages) if m.text.startswith("[autopilot]"))


async def ask(
    questions: Question[object] | Sequence[Question[object]], *answers: native.DecisionAnswer
) -> tuple[object, RuleModel]:
    received: list[object] = []
    scripted = iter(answers)

    class Asker(Autopilot[Sorting]):
        @override
        async def next_action(self, task: Sorting) -> ToolCall | HandOff | Done:
            received.append(await self.decide({"mail": "Invoice"}, questions))
            return Done("Asked.")

    pilot = RuleModel(lambda _question, _state: next(scripted))
    await Agent(model=planner(start(), "Asked."), plugins=[Asker(pilot)]).run(SORT)
    (answer,) = received
    return answer, pilot


async def test_the_autopilot_acts_until_it_hands_off_and_continues_after_the_planner():
    inbox = Inbox()
    model = planner(start(), move_unclear(), "Sorted.")
    pilot = RuleModel()

    result = await mail_agent(model, pilot, inbox).run(SORT)

    assert result.text == "Sorted."
    assert inbox.moved == [(1, "Finance"), (2, "Archive"), (3, "Archive"), (4, "Finance")]
    assert len(model.requests) == 3
    assert len(pilot.requests) == 4


async def test_the_task_model_is_the_tool_schema():
    model = planner("Nothing to do.")

    await mail_agent(model, RuleModel(), Inbox()).run("Hello")

    schema = next(tool for tool in model.requests[0].tools if tool.name == "autopilot").parameters
    assert list(schema["properties"]) == ["rule", "urgent_when"]
    assert schema["properties"]["rule"]["description"] == "How to sort the inbox."


async def test_the_planner_reads_a_report_instead_of_the_autopilot_steps():
    model = planner(start(), move_unclear(), "Sorted.")

    await mail_agent(model, RuleModel(), Inbox()).run(SORT)

    first, handed_over, finished = (request.messages for request in model.requests)
    assert report(handed_over).splitlines() == [
        "[autopilot] No folder clearly fits Hello.",
        "Actions since your last step:",
        '- move {"mail_id": 1, "folder": "Finance"}: moved 1 to Finance',
        '- move {"mail_id": 2, "folder": "Archive"}: moved 2 to Archive',
        "Take one step with a tool call and the autopilot continues after it. "
        "To change its task, call `autopilot` again with the complete new task.",
    ]
    assert report(finished).startswith("[autopilot] The inbox is empty.")
    assert handed_over[: len(first)] == first
    assert finished[: len(handed_over)] == handed_over
    calls = [item.name for message in finished for item in message.tool_calls]
    assert calls == ["autopilot", "move"]


async def test_the_decision_model_gets_exactly_what_next_action_wrote():
    pilot = RuleModel()
    model = planner(start(), move_unclear(), "Sorted.")

    result = await mail_agent(model, pilot, Inbox()).run(SORT)

    second = pilot.requests[1]
    assert second.state == {
        "rule": RULE,
        "mail": NEWSLETTER.model_dump(),
        "recent_actions": ["moved 1 to Finance"],
    }
    assert list(second.questions.values()) == [
        native.NoulQuestion(instructions="Does `mail.text` need an answer today?"),
        native.ChoiceQuestion(
            instructions={"question": "Which folder fits `mail`?"}, criteria=FOLDERS
        ),
    ]
    assert pilot.requests[3].state["recent_actions"] == [
        "moved 1 to Finance",
        "moved 2 to Archive",
        "moved 3 to Archive",
    ]
    events = [event for event in result.events if isinstance(event, AutopilotDecisionEvent)]
    recorded = [to_dict(event.state) for event in events]
    assert recorded == [request.state for request in pilot.requests]
    urgent, folder = events[1].questions
    assert urgent["type"] == "noul"
    assert to_dict(folder["criteria"]) == FOLDERS
    assert [answer["type"] for answer in events[1].answers] == ["noul", "choice"]
    assert events[1].answers[1]["choice"] == "Archive"
    assert (events[1].model, events[1].input_tokens) == ("rules-1", DECISION_TOKENS)


async def test_decisions_are_billed_to_the_decision_model():
    model = planner(start(), move_unclear(), "Sorted.")

    result = await mail_agent(model, RuleModel(), Inbox()).run(SORT)

    recorded = [event for event in result.events if isinstance(event, ModelUsageRecordedEvent)]
    decisions = [event for event in recorded if event.purpose is UsagePurpose.DECISION]
    assert [event.model for event in decisions] == [ModelInfo("rules", provider="offline")] * 4
    assert sum(event.usage.input_tokens for event in recorded) == 4 * DECISION_TOKENS
    assert result.usage.input_tokens == 4 * DECISION_TOKENS


async def test_decisions_count_toward_the_token_budget():
    pilot = RuleModel()
    limits = Limits(token_budget=2 * DECISION_TOKENS)

    result = await mail_agent(planner(start()), pilot, Inbox(), limits=limits).run(SORT)

    assert result.stop_reason is StopReason.TOKEN_BUDGET
    assert len(pilot.requests) == 2


async def test_a_denied_action_goes_to_the_planner():
    model = planner(start(), "I may not move mails.")
    pilot = RuleModel()
    inbox = Inbox()
    approvals = Approvals(rules=ApprovalRules(deny=[Mails.move]))

    await mail_agent(model, pilot, inbox, approvals=approvals).run(SORT)

    assert inbox.moved == []
    assert len(pilot.requests) == 1
    text = report(model.requests[-1].messages)
    assert text.startswith("[autopilot] The last action did not succeed.")
    assert '- move {"mail_id": 1, "folder": "Finance"} (denied): ' in text


async def test_an_action_without_effect_goes_to_the_planner():
    model = planner(start(), "The mail does not move.")
    inbox = Inbox(stuck=True)

    await mail_agent(model, RuleModel(), inbox, limits=Limits(max_steps=12)).run(SORT)

    assert inbox.moved == [(1, "Finance")]
    assert "led to the same action again" in report(model.requests[-1].messages)


async def test_a_failed_decision_costs_the_planner_one_step(caplog):
    model = planner(start(), move_invoice(), move_unclear(), "Sorted.")
    pilot = RuleModel(failures={1})
    inbox = Inbox()

    await mail_agent(model, pilot, inbox).run(SORT)

    assert [mail_id for mail_id, _ in inbox.moved] == [1, 2, 3, 4]
    assert len(pilot.requests) == 4
    text = report(model.requests[1].messages)
    assert text.startswith("[autopilot] The decision model did not answer.\nTake one step")
    assert "status_code: 503" in caplog.text


async def test_two_failed_decisions_in_a_row_end_the_assignment():
    model = planner(start(), move_invoice(), move_unclear(), "Done by hand.")
    pilot = RuleModel(failures={1, 2})
    inbox = Inbox()

    result = await mail_agent(model, pilot, inbox).run(SORT)

    assert result.text == "Done by hand."
    assert inbox.mails == [NEWSLETTER, CONTRACT]
    assert len(pilot.requests) == 2
    text = report(model.requests[-1].messages)
    assert text.startswith("[autopilot] The decision model did not answer.")
    assert text.endswith("Continue without it or give it a new task.")


async def test_an_answer_between_two_failures_keeps_the_assignment():
    by_hand = call(Mails.move, mail_id=UNCLEAR.id, folder="Archive")
    model = planner(start(), move_invoice(), by_hand, "Sorted.")
    pilot = RuleModel(failures={1, 3})
    inbox = Inbox()

    await mail_agent(model, pilot, inbox).run(SORT)

    assert inbox.moved == [(1, "Finance"), (2, "Archive"), (3, "Archive"), (4, "Finance")]
    assert len(pilot.requests) == 4


async def test_a_new_task_from_the_planner_replaces_the_old_one():
    clearer = f"{RULE}. Hello goes to the archive"
    model = planner(start(), call("autopilot", rule=clearer), "Sorted.")
    pilot = RuleModel()
    inbox = Inbox()

    await mail_agent(model, pilot, inbox).run(SORT)

    assert inbox.mails == []
    rules = [request.state["rule"] for request in pilot.requests]
    assert rules == [RULE, RULE, RULE, clearer, clearer]
    assert len(model.requests) == 3


async def test_a_reviewer_checks_an_action_before_it_runs():
    denial = call("final_answer", decision="deny", reason="Invoices stay in the inbox.")
    reviewer = ScriptedModel([denial])
    model = planner(start(), "I leave the invoice.")
    inbox = Inbox()
    approvals = Approvals(
        rules=ApprovalRules(ask=[Mails.move]),
        reviewer=AutoReview(model=reviewer, instructions="Protect invoices."),
    )

    await mail_agent(model, RuleModel(), inbox, approvals=approvals).run(SORT)

    assert inbox.moved == []
    evidence = json.loads(reviewer.requests[0].messages[-1].text)
    assert evidence["action"]["arguments"] == {"mail_id": 1, "folder": "Finance"}
    assert "(denied): Reviewer declined" in report(model.requests[-1].messages)


@pytest.mark.parametrize(
    "unfitting",
    [
        native.ChoiceAnswer(choice="Trash", confidence=1, probabilities={"Trash": 1}),
        native.ChoiceAnswer(choice="Finance", confidence=1, probabilities={}),
        native.NoulAnswer(noul=0),
    ],
)
async def test_an_answer_that_does_not_fit_the_choice_counts_as_no_answer(unfitting):
    def answer(question: native.DecisionQuestion, state: dict) -> native.DecisionAnswer:
        return unfitting if question.type == "choice" else sort_mail(question, state)

    model = planner(start(), "I will do it.")
    inbox = Inbox()

    await mail_agent(model, RuleModel(answer), inbox).run(SORT)

    assert inbox.moved == []
    assert "did not answer" in report(model.requests[-1].messages)


async def test_a_tool_error_in_next_action_reaches_the_planner():
    class BlindSorter(MailSorter):
        @override
        async def next_action(self, task: Sorting) -> ToolCall | HandOff | Done:
            raise ToolError("The inbox did not load.")

    model = planner(start(), "Try later.")
    inbox = Inbox()
    agent = Agent(model=model, plugins=[Mails(inbox), BlindSorter(RuleModel(), inbox)])

    await agent.run(SORT)

    assert "[autopilot] The inbox did not load." in report(model.requests[-1].messages)


async def test_a_new_message_gives_the_planner_the_next_step():
    inbox = Inbox()
    model = planner(start(), "Stopping.")
    agent = mail_agent(model, RuleModel(), inbox)

    async with agent.session() as session, session.stream(SORT) as stream:
        async for event in stream:
            if isinstance(event, AutopilotDecisionEvent) and len(model.requests) == 1:
                await session.steer("Stop, leave the rest")
        result = await stream.result()

    assert result.text == "Stopping."
    assert model.requests[-1].messages[-1].text == "Stop, leave the rest"
    assert inbox.moved == [(1, "Finance")]


async def test_a_text_answer_ends_the_assignment():
    inbox = Inbox()
    model = planner(start(), "Where does Hello go?", move_unclear(), "Moved.")
    pilot = RuleModel()

    async with mail_agent(model, pilot, inbox).session() as session:
        await session.run(SORT)
        asked = len(pilot.requests)
        await session.run("To the archive")

    assert inbox.mails == [CONTRACT]
    assert len(pilot.requests) == asked


async def test_the_last_step_summarizes_without_the_autopilot():
    model = planner(start(), "One mail is sorted.")
    inbox = Inbox()
    limits = Limits(max_steps=3, final_step=FinalStepPolicy.SUMMARIZE)

    result = await mail_agent(model, RuleModel(), inbox, limits=limits).run(SORT)

    assert inbox.moved == [(1, "Finance")]
    assert result.text == "One mail is sorted."


async def test_typed_output_is_left_to_the_planner():
    class Summary(BaseModel):
        sorted: int

    model = planner(start(), move_unclear(), '{"sorted": 4}')

    result = await mail_agent(model, RuleModel(), Inbox()).run(SORT, output=Summary)

    assert result.output == Summary(sorted=4)


async def test_current_state_keeps_the_reports():
    model = planner(start(), move_unclear(), "Sorted.")

    result = await mail_agent(model, RuleModel(), Inbox(), context=CurrentState()).run(SORT)

    assert result.text == "Sorted."
    texts = [message.text for message in model.requests[-1].messages]
    assert sum(text.startswith("[autopilot]") for text in texts) == 2


async def test_typesafe_receives_the_state_and_questions_as_json():
    bodies: list[dict] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        bodies.append(body)
        answers = {
            name: {"type": "noul", "noul": 0.0}
            if question["type"] == "noul"
            else {
                "type": "choice",
                "choice": "Finance",
                "confidence": 1.0,
                "probabilities": {"Finance": 1.0, "Archive": 0.0},
            }
            for name, question in body["questions"].items()
        }
        usage = {"input_tokens": 12, "output_tokens": 1}
        return httpx2.Response(200, json={"model": "jev", "usage": usage, "answers": answers})

    inbox = Inbox([INVOICE])
    transport = httpx2.MockTransport(respond)
    async with AsyncTypeSafeClient(
        api_key="offline", transport=transport, compression=False
    ) as client:
        provider = TypeSafeProvider(typesafe_client=client)
        pilot = TypeSafeModel("jev-latest", provider=provider)
        await mail_agent(planner(start(), "Sorted."), pilot, inbox).run(SORT)

    (body,) = bodies
    assert body["state"] == {"rule": RULE, "mail": INVOICE.model_dump(), "recent_actions": []}
    urgent, folder = body["questions"].values()
    assert urgent["instructions"] == "Does `mail.text` need an answer today?"
    assert folder["criteria"] == FOLDERS
    assert inbox.moved == [(1, "Finance")]


async def test_a_path_the_state_does_not_have_is_logged_once(caplog):
    urgent_when = "Does `mail.body` need an answer today? See `mail.subject`."
    model = planner(start(urgent_when=urgent_when), "Where does Hello go?")

    await mail_agent(model, RuleModel(), Inbox()).run(SORT)

    warnings = [record.getMessage() for record in caplog.records]
    assert warnings == ["Instructions point to `mail.body`, which the state does not have"]


class Priority(StrEnum):
    HIGH = "high"
    LOW = "low"


async def test_a_choice_over_an_enum_answers_with_its_member():
    chosen = native.ChoiceAnswer(
        choice="low", confidence=0.7, probabilities={"high": 0.2, "low": 0.8}
    )

    answer, pilot = await ask(
        Choice("How urgent is `mail`?", {Priority.HIGH: "Today", Priority.LOW: None}), chosen
    )

    assert answer.choice is Priority.LOW
    assert (answer.probability, answer.confidence) == (0.8, 0.7)
    assert dict(answer.probabilities) == {Priority.HIGH: 0.2, Priority.LOW: 0.8}
    (question,) = pilot.requests[0].questions.values()
    assert question.criteria == {"high": "Today", "low": None}
    assert [type(name) for name in question.criteria] == [str, str]


async def test_a_score_answers_with_its_level():
    scored = native.ScoreAnswer(score=1.6, confidence=0.7, probabilities={0: 0.1, 1: 0.2, 2: 0.7})

    answer, pilot = await ask(Score("How angry is `mail`?", ["calm", "annoyed", "furious"]), scored)

    assert answer == ScoreAnswer(1.6, 0.7, {0: 0.1, 1: 0.2, 2: 0.7})
    (question,) = pilot.requests[0].questions.values()
    assert question.criteria == ["calm", "annoyed", "furious"]


async def test_a_list_of_questions_is_answered_in_order():
    questions = [Noul(f"Is `mail` about {topic}?") for topic in ("money", "travel", "work")]
    answers = [native.NoulAnswer(noul=noul) for noul in (0.9, 0.1, 0.4)]

    answer, pilot = await ask(questions, *answers)

    assert answer == (NoulAnswer(0.9), NoulAnswer(0.1), NoulAnswer(0.4))
    assert len(pilot.requests) == 1


async def test_noul_criteria_describe_both_outcomes():
    criteria = NoulCriteria(true="Asks for a reply", false={"what": "Only informs"})

    _, pilot = await ask(Noul("Is `mail` a question?", criteria), native.NoulAnswer(noul=1))

    (question,) = pilot.requests[0].questions.values()
    assert question.criteria == native.NoulCriteria(
        true="Asks for a reply", false={"what": "Only informs"}
    )


async def test_decide_needs_a_question():
    with pytest.raises(ConfigError, match="at least one question"):
        await ask([])


def test_a_choice_needs_an_option():
    with pytest.raises(ConfigError, match="at least one option"):
        Options().choice("Which folder fits `mail`?")


def test_a_score_needs_a_level():
    with pytest.raises(ConfigError, match="at least one level"):
        Score("How angry is `mail`?", [])


def test_options_reject_a_repeated_name():
    options = Options()
    options.add("archive", None, Mails.move, mail_id=1, folder="Archive")

    with pytest.raises(ConfigError, match="Two options are named 'archive'"):
        options.add("archive", None, Mails.move, mail_id=2, folder="Archive")

    assert len(options) == 1


def test_options_reject_arguments_the_tool_does_not_take():
    with pytest.raises(ValueError, match="folder"):
        Options().add("archive", None, Mails.move, mail_id=1, target="Archive")  # ty: ignore


def test_a_call_names_the_tool_and_its_arguments():
    moved = MailSorter.call(Mails.move, mail_id=1, folder="Archive")

    assert (moved.name, to_dict(moved.arguments)) == ("move", {"mail_id": 1, "folder": "Archive"})


def test_a_call_rejects_arguments_the_tool_does_not_take():
    with pytest.raises(ValueError, match="folder"):
        MailSorter.call(Mails.move, mail_id=1, target="Archive")  # ty: ignore


def test_a_call_takes_its_arguments_by_name():
    with pytest.raises(DeclarationError, match="by name"):
        MailSorter.call(Mails.move, 1, folder="Archive")


def test_an_autopilot_declares_its_task():
    class Aimless(Autopilot):
        pass

    with pytest.raises(DeclarationError, match=r"Aimless must declare its task"):
        Aimless(RuleModel())


def test_a_subclass_inherits_the_task_of_its_generic_base():
    class Sorter[TaskT: Sorting](Autopilot[TaskT]):
        pass

    class Cleanup(Sorting):
        older_than_days: int

    class CleanupSorter(Sorter[Cleanup]):
        pass

    assert CleanupSorter(RuleModel())._task_type is Cleanup


def test_a_language_model_is_no_decision_model():
    with pytest.raises(ConfigError, match="requires a decision model"):
        MailSorter("test", Inbox())


async def test_a_reopened_turn_continues_with_the_autopilot():
    store = CrashingStore()

    def crash_on_the_newsletter(
        question: native.DecisionQuestion, state: dict
    ) -> native.DecisionAnswer:
        if state["mail"]["subject"] == "Newsletter":
            store.die()
        return sort_mail(question, state)

    first = mail_agent(planner(start()), RuleModel(crash_on_the_newsletter), Inbox())
    async with first.session(id="inbox", store=store) as session:
        await session.submit(SORT)
        await asyncio.wait_for(store.died.wait(), WAIT_SECONDS)
    store.restart()
    inbox = Inbox(MAILS[1:])
    model = planner("Where does Hello go?")
    pilot = RuleModel()

    async with mail_agent(model, pilot, inbox).session(id="inbox", store=store) as session:
        await finish(session)

    assert inbox.moved == [(2, "Archive")]
    assert pilot.requests[0].state["recent_actions"] == ["moved 1 to Finance"]
    text = report(model.requests[0].messages)
    assert text.startswith("[autopilot] No folder clearly fits Hello.")


async def test_next_action_may_act_without_asking_the_model():
    class RuleSorter(MailSorter):
        @override
        async def next_action(self, task: Sorting) -> ToolCall | HandOff | Done:
            if not self.inbox.mails:
                return Done("Archived everything.")
            return self.call(Mails.move, mail_id=self.inbox.mails[0].id, folder="Archive")

    model = planner(start(), "Archived.")
    pilot = RuleModel()
    inbox = Inbox([NEWSLETTER])

    await Agent(model=model, plugins=[Mails(inbox), RuleSorter(pilot, inbox)]).run(SORT)

    assert inbox.moved == [(2, "Archive")]
    assert pilot.requests == []
    assert "[autopilot] Archived everything." in report(model.requests[-1].messages)
