from dataclasses import replace

import pytest

from harnessed import Agent, Context, ContextStrategy, Harness, Plugin, ReActLoop, tool
from harnessed.errors import ConfigError, ContextLengthExceeded, PluginConflict
from harnessed.events import Step, StepOutcome
from harnessed.models import Model, ModelChunk, ModelRequest, UserMessage
from harnessed.testing import CallbackModel, ScriptedModel


class Silent(Plugin):
    @tool
    def ping(self) -> str:
        """Answer a ping."""
        return "pong"


class LastMessages(ContextStrategy):
    """Send only the most recent messages; the history itself stays complete."""

    def __init__(self, keep: int) -> None:
        super().__init__()
        self.keep = keep

    async def prepare(self, request: ModelRequest, *, model: Model) -> ModelRequest:
        return replace(request, messages=request.messages[-self.keep :])


class DropOnOverflow(ContextStrategy):
    """Send everything until the provider rejects a request, then only the last message."""

    def __init__(self, recovered: list[int]) -> None:
        super().__init__()
        self.recovered = recovered

    async def prepare(self, request: ModelRequest, *, model: Model) -> ModelRequest:
        if self.recovered:
            return replace(request, messages=request.messages[-1:])
        return request

    async def recover(self, request: ModelRequest, *, model: Model) -> bool:
        self.recovered.append(len(request.messages))
        return True


def _overflowing_once() -> CallbackModel:
    """Reject the first request that carries more than one message."""

    async def chunks(request: ModelRequest):
        if len(request.messages) > 1:
            raise ContextLengthExceeded("provider limit")
        yield ModelChunk(text="finished")

    return CallbackModel(chunks)


async def test_a_custom_strategy_shapes_every_request():
    model = ScriptedModel(["one", "two", "three"])
    harness = Harness(model, ReActLoop(), LastMessages(keep=1))
    assert harness.describe().plugins[-1].provides == (ContextStrategy,)
    async with harness.session() as session:
        for text in ("first", "second", "third"):
            await session.run(text)
        assert len(session.messages) == 6
    assert [len(request.messages) for request in model.requests] == [1, 1, 1]
    assert model.requests[-1].messages[0].text == "third"


async def test_a_strategy_that_recovers_retries_the_turn_with_a_new_step():
    recovered: list[int] = []
    model = _overflowing_once()
    harness = Harness(model, ReActLoop(), DropOnOverflow(recovered))
    async with harness.session() as session:
        await session.append_message(_user("earlier"))
        result = await session.run("task")
    assert result.text == "finished"
    assert recovered == [2]
    ended = [event.reason for event in result.events if isinstance(event, Step.EndedEvent)]
    assert ended == [StepOutcome.CONTEXT_LIMIT, StepOutcome.COMPLETED]
    assert [len(request.messages) for request in model.requests] == [2, 1]


async def test_a_harness_without_a_strategy_compacts_nothing():
    harness = Harness(ScriptedModel(["one"]), ReActLoop())
    async with harness.session() as session:
        await session.run("first")
        assert await session.compact() is None
        assert len(session.messages) == 2
    overflowing = Harness(_overflowing_once(), ReActLoop())
    async with overflowing.session() as session:
        await session.append_message(_user("earlier"))
        with pytest.raises(ContextLengthExceeded):
            await session.run("task")


async def test_the_default_operations_of_a_strategy_change_nothing():
    class Inert(ContextStrategy):
        pass

    harness = Harness(_overflowing_once(), ReActLoop(), Inert())
    async with harness.session() as session:
        await session.append_message(_user("earlier"))
        assert await session.compact() is None
        with pytest.raises(ContextLengthExceeded):
            await session.run("task")


async def test_an_agent_takes_a_custom_strategy():
    model = ScriptedModel(["one", "two"])
    agent = Agent(model=model, context=LastMessages(keep=1))
    assert isinstance(agent.context, LastMessages)
    async with agent.session() as session:
        await session.run("first")
        await session.run("second")
    assert [len(request.messages) for request in model.requests] == [1, 1]
    with pytest.raises(ConfigError, match="ContextStrategy"):
        Agent(context=Silent())  # ty: ignore[invalid-argument-type]
    with pytest.raises(PluginConflict, match="context"):
        Agent(plugins=[LastMessages(keep=1)])


async def test_a_mounted_strategy_answers_until_it_is_removed():
    model = ScriptedModel(["one", "two", "three"])
    async with Agent(model=model, context=Context()).session() as session:
        await session.run("first")
        async with session.mount(LastMessages(keep=1)):
            await session.run("second")
        await session.run("third")
    assert [len(request.messages) for request in model.requests] == [1, 1, 5]


def _user(text: str) -> UserMessage:
    return UserMessage(text)
