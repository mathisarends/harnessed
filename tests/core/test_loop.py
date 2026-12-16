import asyncio

import pytest

from harnessed import (
    ActiveTurn,
    Agent,
    Limits,
    Loop,
    Plugin,
    ReActLoop,
    StepSettings,
    hook,
    tool,
)
from harnessed.errors import ConfigError, PluginConflict
from harnessed.events import (
    AssistantMessageEvent,
    InboxRemovalReason,
    InboxRemovedEvent,
    StepStartedEvent,
    TurnEndedEvent,
    TurnOutcome,
)
from harnessed.hooks import BeforeNextStep
from harnessed.models import ToolStatus, UserMessage
from harnessed.testing import ScriptedModel, call
from tests._commits import CommitRecorder

_DEADLINE_SECONDS = 5
_REJECTED_INPUT_ID = "reject-before-step"


class Silent(Plugin):
    @tool
    def ping(self) -> str:
        """Answer a ping."""
        return "pong"


class SingleStep(Loop):
    """Answer with one model step; tool results are not sent back to the model."""

    async def run_turn(self, turn: ActiveTurn) -> None:
        await turn.start()
        if await turn.step() is not None:
            await turn.end()


class Limited(Loop):
    """Step until the model stops calling tools and record the limit each turn ran with."""

    def __init__(self, limits: list[int | None]) -> None:
        super().__init__()
        self.limits = limits

    async def run_turn(self, turn: ActiveTurn) -> None:
        start = await turn.start()
        self.limits.append(start.limits.max_steps)
        while True:
            step = await turn.step()
            if step is None:
                return
            called_tools = any(
                isinstance(event, AssistantMessageEvent) and event.message.tool_calls
                for event in step.events
            )
            if not called_tools and await turn.may_stop():
                await turn.end()
                return


class Forgetful(Loop):
    async def run_turn(self, turn: ActiveTurn) -> None:
        await turn.start()


class RejectSelectedInput(Loop):
    async def run_turn(self, turn: ActiveTurn) -> None:
        start = await turn.start()
        if start.input_id == _REJECTED_INPUT_ID:
            await turn.end(outcome=TurnOutcome.REJECTED)
        elif await turn.step() is not None:
            await turn.end()


class Unbounded(Loop):
    async def run_turn(self, turn: ActiveTurn) -> None:
        await turn.start()
        while await turn.step() is not None:
            pass


def _scripted(*script: object) -> ScriptedModel:
    return ScriptedModel(list(script))


async def test_a_custom_loop_decides_the_steps_of_a_turn():
    agent = Agent(model=_scripted(call("ping"), "unused"), loop=SingleStep(), plugins=[Silent()])
    async with agent.session() as session:
        result = await session.run("ping")
        assert session.model_request_count == 1
    ((_, output),) = result.tool_calls
    assert output.status is ToolStatus.OK
    ended = result.events[-1]
    assert isinstance(ended, TurnEndedEvent)
    assert ended.reason is TurnOutcome.COMPLETED
    assert [event.step for event in result.events if isinstance(event, StepStartedEvent)] == [1]


async def test_a_loop_rejects_only_its_input_and_commits_the_turn_once() -> None:
    store = CommitRecorder(documents=True)
    model = _scripted("accepted")
    agent = Agent(model=model, loop=RejectSelectedInput())
    message = UserMessage("reject this", id=_REJECTED_INPUT_ID)
    async with agent.session(id="early-rejection", store=store) as session:
        await session.pause()
        rejected = await session.submit(message)
        accepted = await session.submit("please continue")
        await session.resume()
        async with asyncio.timeout(_DEADLINE_SECONDS):
            result = await rejected.result()
            ended = result.events[-1]
            assert isinstance(ended, TurnEndedEvent)
            assert ended.reason is TurnOutcome.REJECTED
            removed = InboxRemovedEvent(message.id, InboxRemovalReason.REJECTED)
            assert result.events[-2:] == (removed, ended)
            reply = await accepted.result()
            await session.wait_until_idle()
        assert reply.text == "accepted"

    delivered = [commit.events for commit in store.commits]
    assert [events[-2:] for events in delivered if ended in events] == [(removed, ended)]
    async with agent.session(id="early-rejection", store=store) as reopened:
        async with asyncio.timeout(_DEADLINE_SECONDS):
            await reopened.wait_until_idle()
        assert [message.text for message in reopened.messages] == ["please continue", "accepted"]
    (request,) = model.requests
    assert [message.text for message in request.messages] == ["please continue"]


async def test_an_agent_takes_a_custom_loop():
    agent = Agent(model=_scripted(call("ping"), "unused"), loop=SingleStep(), plugins=[Silent()])
    assert isinstance(agent.loop, SingleStep)
    async with agent.session() as session:
        await session.run("ping")
        assert session.model_request_count == 1
    with pytest.raises(ConfigError, match="Loop"):
        Agent(loop=Silent())  # ty: ignore[invalid-argument-type]
    with pytest.raises(PluginConflict, match="loop"):
        Agent(plugins=[SingleStep()])


def test_a_listed_plugin_cannot_take_the_loop_slot():
    class Claimed(Plugin, slot="loop"):
        pass

    with pytest.raises(PluginConflict, match="loop"):
        Agent(plugins=[Claimed()])


def test_a_custom_loop_runs_its_steps_with_the_react_loop_defaults():
    assert SingleStep().step_settings == StepSettings()
    assert ReActLoop().step_settings == StepSettings()
    configured = ReActLoop(tool_timeout_seconds=5.0, max_parallel_tools=2, output_retries=0)
    assert configured.step_settings == StepSettings(
        tool_timeout_seconds=5.0, max_parallel_tools=2, output_retries=0
    )


async def test_a_step_limit_submitted_with_the_input_binds_a_custom_loop():
    limits: list[int | None] = []
    script = _scripted(call("ping"), "done", call("ping"))
    agent = Agent(
        model=script, loop=Limited(limits), limits=Limits(default_steps=5), plugins=[Silent()]
    )
    async with agent.session() as session:
        first = await session.run("ping")
        second = await session.run("ping", max_steps=1)
    assert limits == [5, 1]
    assert first.text == "done"
    outcomes = [
        ended.reason
        for ended in (first.events[-1], second.events[-1])
        if isinstance(ended, TurnEndedEvent)
    ]
    assert outcomes == [TurnOutcome.COMPLETED, TurnOutcome.MAX_STEPS]


async def test_a_loop_cannot_step_past_the_limit_of_its_turn():
    agent = Agent(
        model=_scripted(call("ping"), call("ping"), call("ping")),
        loop=Unbounded(),
        plugins=[Silent(), Limits(max_steps=2)],
    )
    async with agent.session() as session:
        result = await session.run("ping")
        assert result.events[-1] == TurnEndedEvent(result.turn_id, TurnOutcome.MAX_STEPS)
        assert session.model_request_count == 2


async def test_a_loop_that_leaves_its_turn_open_fails_the_run():
    agent = Agent(model=_scripted("unused"), loop=Forgetful())
    async with agent.session() as session:
        with pytest.raises(RuntimeError, match=r"Forgetful.run_turn\(\) returned without ending"):
            await session.run("hello")


async def test_a_mounted_loop_drives_the_turns_until_it_is_removed():
    agent = Agent(
        model=_scripted(call("ping"), call("ping"), "done"),
        plugins=[Silent()],
    )
    async with agent.session() as session:
        async with session.mount(SingleStep()):
            await session.run("ping")
            assert session.model_request_count == 1
        result = await session.run("ping")
        assert session.model_request_count == 3
    assert result.text == "done"


async def test_plugin_can_end_an_unbounded_custom_loop_before_another_step():
    class StopAfterTool(Plugin):
        @hook(BeforeNextStep)
        def stop(self, event: BeforeNextStep) -> TurnOutcome:
            assert event.budget is None and event.step == 2
            return TurnOutcome.STOPPED

    model = _scripted(call("ping"))
    agent = Agent(model=model, loop=Unbounded(), plugins=[Silent(), StopAfterTool()])
    result = await agent.run("ping")
    assert result.events[-1] == TurnEndedEvent(result.turn_id, TurnOutcome.STOPPED)
    assert len(model.requests) == 1
