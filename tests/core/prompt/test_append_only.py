from itertools import pairwise

import pytest

from harnessed import (
    Agent,
    Compaction,
    Context,
    CurrentState,
    Plugin,
    Skill,
    hook,
    tool,
)
from harnessed.events import ModelRequestedEvent, PrefixChange
from harnessed.hooks import Next, PrepareRequest, PreStep, StepDecision
from harnessed.models import ModelRequest, SystemMessage, ToolMessage, UserMessage
from harnessed.plugins import LatestObservationOnly, Skills
from harnessed.sessions import SessionState
from harnessed.testing import ExtractiveSummarizer, ScriptedModel, call
from tests._audit import Audit

WITHDRAWN = "The instructions from 'Guidance' no longer apply."


class Guidance(Plugin):
    def __init__(self, text: str = "Runtime guidance.") -> None:
        super().__init__()
        self.text = text

    def instructions(self) -> str:
        return self.text


class Inspection(Plugin):
    @tool(readonly=True)
    def inspect(self) -> str:
        return "Inspected."


class Page(Plugin):
    @hook(PreStep)
    async def observe(self, event: PreStep, next_: Next[StepDecision]) -> StepDecision:
        event.session.observe(UserMessage("page"), source="browser")
        return await next_()


class Reminder(Plugin):
    @hook(PrepareRequest)
    async def remind(self, event: PrepareRequest, next_: Next[ModelRequest]) -> ModelRequest:
        request = await next_()
        return request.append_message(SystemMessage(f"Step {event.step}"))


def manual_compaction() -> Context:
    return Context(
        compaction=Compaction(
            trigger=lambda _: False, keep_last_steps=1, summarizer=ExtractiveSummarizer()
        )
    )


def texts(request: ModelRequest) -> list[str]:
    return [message.text for message in request.messages]


def prefix_changes(audit: Audit) -> list[PrefixChange | None]:
    return [e.prefix_change for e in audit.events if isinstance(e, ModelRequestedEvent)]


async def test_requests_only_grow_while_instructions_come_change_and_go():
    model = ScriptedModel(["one", "two", "three", "four", "five"])
    async with Agent(model=model, instructions="Fixed.").session() as session:
        audit = Audit(session)
        await session.run("Before")
        async with session.mount(Guidance()):
            await session.run("Mounted")
        async with session.mount(Guidance("Other guidance.")):
            await session.run("Replaced")
        await session.run("Removed")
        await session.run("Unchanged")

    for earlier, later in pairwise(model.requests):
        assert later.messages[: len(earlier.messages)] == earlier.messages
    assert prefix_changes(audit) == [None] * 5
    assert [text for text in texts(model.requests[-1]) if "'Guidance'" in text] == [
        "Instructions from 'Guidance':\n\nRuntime guidance.",
        "These instructions from 'Guidance' replace the earlier ones:\n\nOther guidance.",
        WITHDRAWN,
    ]


async def test_reopening_repeats_no_instructions_the_conversation_already_states():
    model = ScriptedModel(["one", "two", "three"])
    agent = Agent(model=model, instructions="Fixed.")
    async with agent.session() as session:
        await session.run("Before")
        await session.mount(Guidance())
        await session.run("Mounted")
        state = SessionState.from_json(session.state().to_json())
    async with agent.session(state=state) as session:
        await session.mount(Guidance())
        await session.run("Reopened")

    _, mounted, reopened = model.requests
    assert texts(reopened) == [*texts(mounted), "two", "Reopened"]


async def test_reopening_without_the_mount_withdraws_its_instructions():
    model = ScriptedModel(["one", "two", "three"])
    agent = Agent(model=model, instructions="Fixed.")
    async with agent.session() as session:
        await session.run("Before")
        await session.mount(Guidance())
        await session.run("Mounted")
        state = SessionState.from_json(session.state().to_json())
    async with agent.session(state=state) as session:
        await session.run("Reopened")

    assert texts(model.requests[-1])[-2:] == [WITHDRAWN, "Reopened"]


async def test_compaction_keeps_the_current_statement_of_each_source():
    model = ScriptedModel(["one", "two", "three", "four"])
    agent = Agent(model=model, instructions="Fixed.", context=manual_compaction())
    async with agent.session() as session:
        await session.run("Before")
        async with session.mount(Guidance()):
            await session.run("Mounted")
        await session.mount(Guidance("Other guidance."))
        await session.run("Replaced")
        applied = await session.compact()
        assert applied is not None and "Runtime guidance." not in applied.summary
        audit = Audit(session)
        await session.run("After")

    stated = [text for text in texts(model.requests[-1]) if "'Guidance'" in text]
    assert stated == [
        "These instructions from 'Guidance' replace the earlier ones:\n\nOther guidance."
    ]
    assert model.requests[-1].messages[0] == model.requests[0].messages[0]
    assert prefix_changes(audit)[-1] is PrefixChange.COMPACTION


async def test_a_skill_removed_by_compaction_is_restated_in_the_same_request():
    skill = Skill(name="testing", description="Run tests.", instructions="Run pytest.")
    compacting: list[bool] = []
    context = Context(
        compaction=Compaction(
            trigger=lambda _: bool(compacting),
            keep_last_steps=1,
            summarizer=ExtractiveSummarizer(),
            max_summary_tokens=8,
        )
    )
    model = ScriptedModel([call("load_skill", name="testing"), "loaded", "two", "three"])
    agent = Agent(model=model, plugins=[Skills(skill)], context=context)
    async with agent.session() as session:
        await session.run("Load the skill")
        compacting.append(True)
        await session.run("Compact now")
        compacting.clear()
        await session.run("Go on")

    _, _, compacted, following = model.requests
    assert not any(isinstance(message, ToolMessage) for message in compacted.messages)
    restated = "Instructions from 'skill:testing':\n\nRun pytest."
    assert texts(compacted)[-1] == restated
    assert texts(following).count(restated) == 1


async def test_current_state_keeps_the_latest_statement_and_loaded_skills():
    skill = Skill(name="testing", description="Run tests.", instructions="Run pytest.")
    model = ScriptedModel(["one", call("load_skill", name="testing"), "two", "three"])
    agent = Agent(model=model, plugins=[Skills(skill)], context=CurrentState())
    async with agent.session() as session:
        await session.run("Before")
        async with session.mount(Guidance()):
            await session.run("Mounted")
        await session.run("After")

    final = model.requests[-1]
    assert texts(final)[1:] == [
        "Instructions from 'skill:testing':\n\nRun pytest.",
        WITHDRAWN,
        "After",
    ]


async def test_a_mounted_tool_names_the_tools_as_the_change():
    async with Agent(model=ScriptedModel(["one", "two", "three"])).session() as session:
        audit = Audit(session)
        await session.run("Before")
        await session.mount(Inspection())
        await session.run("Mounted")
        await session.run("After")

    assert prefix_changes(audit) == [None, PrefixChange.TOOLS, None]


async def test_a_strategy_that_drops_history_names_the_messages_as_the_change():
    model = ScriptedModel([call(Inspection.inspect), "one", "two"])
    context = Context(compaction=None)
    agent = Agent(model=model, plugins=[Inspection(), Trimmed()], context=context)
    async with agent.session() as session:
        audit = Audit(session)
        await session.run("First")
        await session.run("Second")

    assert prefix_changes(audit) == [None, PrefixChange.MESSAGES, PrefixChange.MESSAGES]


class Trimmed(Plugin):
    @hook(PrepareRequest)
    async def trim(self, event: PrepareRequest, next_: Next[ModelRequest]) -> ModelRequest:
        request = await next_()
        return ModelRequest(request.messages[-1:], request.tools, request.settings)


@pytest.mark.parametrize(
    ("plugins", "changing"),
    [
        pytest.param([], 0, id="history"),
        pytest.param([Reminder()], 1, id="request-only"),
        pytest.param([Page()], 0, id="kept-observations"),
        pytest.param([Page(), LatestObservationOnly()], 1, id="replaced-observation"),
    ],
)
async def test_requests_count_the_messages_the_next_one_repeats(plugins, changing):
    model = ScriptedModel(["one", "two"])
    agent = Agent(model=model, instructions="Fixed.", plugins=plugins)
    async with agent.session() as session:
        audit = Audit(session)
        await session.run("First")
        await session.run("Second")

    first, second = model.requests
    assert first.stable_messages == len(first.messages) - changing
    assert second.stable_messages == len(second.messages) - changing
    assert second.messages[: first.stable_messages] == first.messages[: first.stable_messages]
    assert prefix_changes(audit) == [None, None]
