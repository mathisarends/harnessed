import asyncio
import json
from collections.abc import AsyncIterator

import pytest
from pydantic import BaseModel, create_model

from harnessed import Agent, Plugin, tool
from harnessed.events import OutputValidatedEvent, TurnEndedEvent, TurnOutcome
from harnessed.models import (
    AssistantMessage,
    ModelChunk,
    ModelInfo,
    ModelRequest,
    ModelResponse,
    OutputMode,
    ToolCall,
    ToolMessage,
)
from harnessed.sessions import SessionCommit
from harnessed.testing import CallbackModel, ScriptedModel
from tests._commits import CommitRecorder
from tests._crashes import WAIT_SECONDS, CrashingStore, finish

NOTES: list[str] = []


class Notes(Plugin):
    """A write the resumed turn must not repeat."""

    @tool
    async def note(self) -> str:
        NOTES.append("note")
        return "noted"


class Street(BaseModel):
    name: str
    number: int


class Address(BaseModel):
    street: Street
    city: str
    postal_code: str


class Person(BaseModel):
    name: str
    addresses: list[Address]
    manager: "Person | None" = None


class Directory(BaseModel):
    """A nested output type whose JSON schema is much larger than its key."""

    people: list[Person]
    departments: dict[str, list[Person]]
    headquarters: Address


def _keys(value: object) -> set[str]:
    if isinstance(value, dict):
        return set(value).union(*(_keys(item) for item in value.values()))
    if isinstance(value, list):
        return set().union(*(_keys(item) for item in value))
    return set()


def _key(output: type) -> str:
    return f"{output.__module__}:{output.__qualname__}"


async def test_queued_input_stores_the_output_type_key_without_its_schema():
    store = CommitRecorder(documents=True)
    async with Agent(model=ScriptedModel([])).session(id="case", store=store) as session:
        await session.pause()
        await session.submit("List everyone", output=Directory)
    document = store.checkpoints["case"]
    (queued,) = document["inbox"]
    assert queued["output_type"] == _key(Directory)
    assert not _keys(document) & {"json_schema", "output_schema", "$defs", "properties"}


async def test_the_open_turn_stores_the_output_type_key_without_its_schema():
    store, asked = CrashingStore(), asyncio.Event()

    async def respond(request: ModelRequest) -> AsyncIterator[ModelChunk]:
        if isinstance(request.messages[-1], ToolMessage):
            asked.set()
            await asyncio.Event().wait()
        yield ModelChunk(tool_call=ToolCall("note"))

    agent = Agent(model=CallbackModel(respond), plugins=[Notes()])
    async with agent.session(id="case", store=store) as session:
        await session.submit("List everyone", output=Directory)
        await asyncio.wait_for(asked.wait(), WAIT_SECONDS)
        store.die()
    document = store.checkpoints["case"]
    assert document["turn"]["start"]["output_type"] == _key(Directory)
    assert not _keys(document) & {"json_schema", "output_schema", "$defs", "properties"}


def _answer(mode: OutputMode, arguments: dict) -> ModelResponse | list[ModelChunk]:
    if mode is OutputMode.NATIVE:
        return ModelResponse(AssistantMessage(json.dumps(arguments)))
    return [ModelChunk(tool_call=ToolCall("final_answer", arguments))]


def _info(mode: OutputMode) -> ModelInfo:
    return ModelInfo("model", supports_structured_output=mode is OutputMode.NATIVE)


async def _crash_after_a_tool(store: CrashingStore, mode: OutputMode, output: object) -> None:
    asked = asyncio.Event()

    async def respond(request: ModelRequest) -> AsyncIterator[ModelChunk]:
        if isinstance(request.messages[-1], ToolMessage):
            asked.set()
            await asyncio.Event().wait()
        yield ModelChunk(tool_call=ToolCall("note"))

    first = Agent(model=CallbackModel(respond, info=_info(mode)), plugins=[Notes()])
    async with first.session(id="case", store=store) as session:
        await session.submit("Answer", output=output)
        await asyncio.wait_for(asked.wait(), WAIT_SECONDS)
        store.die()
    store.restart()


@pytest.mark.parametrize("mode", [OutputMode.TOOL, OutputMode.NATIVE])
async def test_a_crashed_turn_continues_with_the_output_type_as_it_is_now(mode):
    NOTES.clear()
    stored = create_model("Answer", __module__=__name__, value=(int, ...))
    deployed = create_model("Answer", __module__=__name__, value=(int, ...), reason=(str, ...))
    store = CrashingStore()
    await _crash_after_a_tool(store, mode, stored)
    model = ScriptedModel([_answer(mode, {"value": 7, "reason": "checked"})], info=_info(mode))
    second = Agent(model=model, plugins=[Notes()])
    async with second.session(id="case", store=store, restore_outputs=[deployed]) as session:
        await finish(session)
        validated = session.last(OutputValidatedEvent)
    (request,) = model.requests
    assert request.output_schema is not None and request.output_schema.mode is mode
    assert "reason" in request.output_schema.json_schema["properties"]
    assert validated is not None and validated.data == {"value": 7, "reason": "checked"}
    assert NOTES == ["note"]


@pytest.mark.parametrize("mode", [OutputMode.TOOL, OutputMode.NATIVE])
async def test_a_crashed_turn_returns_a_wrapped_value(mode):
    NOTES.clear()
    store = CrashingStore()
    await _crash_after_a_tool(store, mode, list[int])
    model = ScriptedModel([_answer(mode, {"output": [1, 2, 3]})], info=_info(mode))
    second = Agent(model=model, plugins=[Notes()])
    async with second.session(id="case", store=store, restore_outputs=[list[int]]) as session:
        await finish(session)
        validated = session.last(OutputValidatedEvent)
    (request,) = model.requests
    assert request.output_schema is not None and request.output_schema.wrapped
    assert validated is not None and validated.data == {"output": (1, 2, 3)}
    assert NOTES == ["note"]


class Answered(CrashingStore):
    """Die right after the commit that stores the model's final answer."""

    async def write(self, commit: SessionCommit) -> None:
        await super().write(commit)
        if any(isinstance(m.message, AssistantMessage) for m in commit.messages):
            self.die()


async def test_an_answer_accepted_before_the_crash_is_not_requested_again():
    store = Answered()
    answer = {"output": [1, 2, 3]}
    reply = ModelResponse(AssistantMessage("Done.", (ToolCall("final_answer", answer),)))
    async with Agent(model=ScriptedModel([reply])).session(id="case", store=store) as session:
        await session.submit("Count", output=list[int])
        await asyncio.wait_for(store.died.wait(), WAIT_SECONDS)
    store.restart()
    (accepted,) = store.checkpoints["case"]["turn"]["latest"]["accepted"]
    assert accepted["data"] == answer
    second = ScriptedModel([])
    opened = Agent(model=second).session(id="case", store=store, restore_outputs=[list[int]])
    async with opened as session:
        await finish(session)
        ended = session.last(TurnEndedEvent)
    assert second.requests == []
    assert ended is not None and ended.reason is TurnOutcome.COMPLETED
