from collections.abc import Awaitable, Callable

import pytest
from pydantic import BaseModel

from harnessed import (
    ActiveTurn,
    Approvals,
    Harness,
    Loop,
    Plugin,
    ReActLoop,
    StepLimit,
    StepSettings,
    tool,
)
from harnessed.events import (
    ModelRequestedEvent,
    StepStartedEvent,
    TurnEndedEvent,
    TurnOutcome,
)
from harnessed.models import (
    AssistantMessage,
    Decision,
    ModelInfo,
    ModelRequest,
    ModelUsage,
    Role,
    ToolCall,
    ToolResult,
    ToolStatus,
)
from harnessed.testing import ScriptedModel, call
from tests._commits import CommitRecorder

_CHOOSER = ModelInfo("chooser")

type _Misuse = Callable[[ActiveTurn, ModelRequest], Awaitable[None]]


class Lights(Plugin):
    def __init__(self, lit: list[str]) -> None:
        super().__init__()
        self.lit = lit

    @tool
    def turn_on(self, room: str) -> str:
        """Turn on the light of a room."""
        self.lit.append(room)
        return f"{room} is lit"


class Verdict(BaseModel):
    lit: bool


class WholeStep(Loop):
    async def run_turn(self, turn: ActiveTurn) -> None:
        await turn.start()
        if await turn.step() is not None:
            await turn.end()


class ComposedStep(Loop):
    """Run the operations of ``step()`` one by one."""

    async def run_turn(self, turn: ActiveTurn) -> None:
        await turn.start()
        request = await turn.open_step()
        if request is None:
            return
        reply = await turn.respond(request)
        if reply is None:
            return
        await turn.call_tools(reply.tool_calls)
        await turn.close_step()
        await turn.end()


class Choose(Loop):
    """Answer each step with a prepared reply instead of asking a model."""

    def __init__(
        self,
        *replies: AssistantMessage,
        usage: ModelUsage | None = None,
        ends_turn: bool = True,
        requests: list[ModelRequest] | None = None,
        results: list[ToolResult] | None = None,
    ) -> None:
        super().__init__()
        self.replies = replies
        self.usage = usage
        self.ends_turn = ends_turn
        # A session runs its own instance of the loop, so observations go to the caller's lists.
        self.requests = requests if requests is not None else []
        self.results = results if results is not None else []

    async def run_turn(self, turn: ActiveTurn) -> None:
        await turn.start()
        for reply in self.replies:
            request = await turn.open_step()
            if request is None:
                return
            self.requests.append(request)
            await turn.record(request, reply, model=_CHOOSER, usage=self.usage)
            results = await turn.call_tools(reply.tool_calls)
            self.results.extend(results)
            await turn.close_step()
        if self.ends_turn and not turn.ended:
            await turn.end()


class HandOver(Loop):
    """Let a second loop continue the turn the first one left open."""

    def __init__(self, first: Loop, backup: Loop) -> None:
        super().__init__()
        self.first = first
        self.backup = backup

    @property
    def step_settings(self) -> StepSettings:
        return self.backup.step_settings

    async def run_turn(self, turn: ActiveTurn) -> None:
        await self.first.run_turn(turn)
        if not turn.ended:
            await self.backup.run_turn(turn)


class Undecided(Loop):
    """Open a step and leave it unanswered for the loop that continues the turn."""

    def __init__(self, requests: list[ModelRequest | None]) -> None:
        super().__init__()
        self.requests = requests

    async def run_turn(self, turn: ActiveTurn) -> None:
        await turn.start()
        first = await turn.open_step()
        again = await turn.open_step()
        self.requests.extend((first, again))


class AskAnother(Loop):
    def __init__(self, other: ScriptedModel) -> None:
        super().__init__()
        self.other = other

    async def run_turn(self, turn: ActiveTurn) -> None:
        await turn.start()
        request = await turn.open_step()
        if request is None:
            return
        await turn.respond(request, model=self.other)
        await turn.close_step()
        await turn.end()


class Misused(Loop):
    def __init__(self, misuse: _Misuse) -> None:
        super().__init__()
        self.misuse = misuse

    async def run_turn(self, turn: ActiveTurn) -> None:
        await turn.start()
        request = await turn.open_step()
        if request is None:
            return
        await self.misuse(turn, request)


def _light(room: str) -> AssistantMessage:
    return AssistantMessage(tool_calls=(ToolCall("turn_on", {"room": room}),))


async def _runs_a_call_the_reply_did_not_make(turn: ActiveTurn, request: ModelRequest) -> None:
    await turn.record(request, _light("hall"), model=_CHOOSER)
    await turn.call_tools((ToolCall("turn_on", {"room": "attic"}),))


async def _runs_a_call_twice(turn: ActiveTurn, request: ModelRequest) -> None:
    reply = _light("hall")
    await turn.record(request, reply, model=_CHOOSER)
    await turn.call_tools(reply.tool_calls)
    await turn.call_tools(reply.tool_calls)


async def _closes_before_running_the_calls(turn: ActiveTurn, request: ModelRequest) -> None:
    await turn.record(request, _light("hall"), model=_CHOOSER)
    await turn.close_step()


async def _answers_twice(turn: ActiveTurn, request: ModelRequest) -> None:
    await turn.record(request, AssistantMessage("first"), model=_CHOOSER)
    await turn.record(request, AssistantMessage("second"), model=_CHOOSER)


async def _opens_the_next_step_before_closing(turn: ActiveTurn, request: ModelRequest) -> None:
    await turn.record(request, AssistantMessage("answered"), model=_CHOOSER)
    await turn.open_step()


async def _closes_without_a_reply(turn: ActiveTurn, request: ModelRequest) -> None:
    del request
    await turn.close_step()


async def _repeats_a_call_id(turn: ActiveTurn, request: ModelRequest) -> None:
    first = ToolCall("turn_on", {"room": "hall"}, "same")
    second = ToolCall("turn_on", {"room": "attic"}, "same")
    await turn.record(request, AssistantMessage(tool_calls=(first, second)), model=_CHOOSER)


async def test_composed_operations_write_the_records_of_a_whole_step() -> None:
    records: list[list[type]] = []
    for loop in (WholeStep(), ComposedStep()):
        lit: list[str] = []
        model = ScriptedModel([call("turn_on", room="hall")])
        async with Harness(model, loop, Lights(lit)).session() as session:
            result = await session.run("light the hall")
        records.append([type(event) for event in result.events])
        assert lit == ["hall"]
    assert records[0] == records[1]


async def test_recorded_reply_runs_its_tool_calls_without_a_model() -> None:
    lit: list[str] = []
    loop = Choose(_light("hall"), usage=ModelUsage(7, 2))
    async with Harness(loop, Lights(lit)).session() as session:
        result = await session.run("light the hall")
        assert session.model_request_count == 1
        assert session.usage == ModelUsage(7, 2)
    assert lit == ["hall"]
    assert [output.status for _, output in result.tool_calls] == [ToolStatus.OK]
    (requested,) = [event for event in result.events if isinstance(event, ModelRequestedEvent)]
    assert requested.model == _CHOOSER
    ended = result.events[-1]
    assert isinstance(ended, TurnEndedEvent)
    assert (ended.reason, ended.usage) == (TurnOutcome.COMPLETED, ModelUsage(7, 2))


async def test_prepared_request_holds_the_history_and_visible_tools() -> None:
    requests: list[ModelRequest] = []
    loop = Choose(AssistantMessage("noted"), requests=requests)
    async with Harness(loop, Lights([])).session() as session:
        await session.run("light the hall")
    (request,) = requests
    assert [message.text for message in request.messages] == ["light the hall"]
    assert [definition.name for definition in request.tools] == ["turn_on"]


async def test_call_tools_returns_results_in_call_order() -> None:
    lit: list[str] = []
    reply = AssistantMessage(
        tool_calls=(ToolCall("turn_on", {"room": "hall"}), ToolCall("turn_on", {"room": "attic"}))
    )
    results: list[ToolResult] = []
    async with Harness(Choose(reply, results=results), Lights(lit)).session() as session:
        await session.run("light the house")
    assert [result.text for result in results] == ["hall is lit", "attic is lit"]


async def test_denied_call_is_not_run_and_returns_its_denial() -> None:
    lit: list[str] = []
    results: list[ToolResult] = []
    loop = Choose(_light("hall"), results=results)
    approvals = Approvals(default=Decision.ALLOW, deny={Lights.turn_on})
    async with Harness(loop, approvals, Lights(lit)).session() as session:
        await session.run("light the hall")
    assert lit == []
    assert [result.status for result in results] == [ToolStatus.DENIED]


async def test_recorded_step_reopens_from_a_stored_session() -> None:
    store = CommitRecorder(documents=True)
    harness = Harness(Choose(_light("hall"), AssistantMessage("The hall is lit.")), Lights([]))
    async with harness.session(id="lights", store=store) as session:
        await session.run("light the hall")
    async with harness.session(id="lights", store=store) as reopened:
        roles = [message.role for message in reopened.messages]
    assert roles == [Role.USER, Role.ASSISTANT, Role.TOOL, Role.ASSISTANT]


async def test_second_loop_continues_the_turn_a_first_loop_left_open() -> None:
    lit: list[str] = []
    model = ScriptedModel(["The hall is lit."])
    loop = HandOver(Choose(_light("hall"), ends_turn=False), ReActLoop())
    async with Harness(model, loop, Lights(lit)).session() as session:
        result = await session.run("light the hall")
        assert session.model_request_count == 2
    assert result.text == "The hall is lit."
    (request,) = model.requests
    assert [message.role for message in request.messages] == [Role.USER, Role.ASSISTANT, Role.TOOL]
    assert request.messages[-1].text == "hall is lit"


async def test_unanswered_step_is_answered_by_the_loop_that_continues_the_turn() -> None:
    requests: list[ModelRequest | None] = []
    model = ScriptedModel(["answered by the model"])
    loop = HandOver(Undecided(requests), ReActLoop())
    async with Harness(model, loop).session() as session:
        result = await session.run("which room is lit?")
    assert result.text == "answered by the model"
    first, again = requests
    assert first is not None and again is first
    assert [event.step for event in result.events if isinstance(event, StepStartedEvent)] == [1]


async def test_step_is_answered_by_a_model_other_than_the_sessions() -> None:
    unused = ScriptedModel([])
    other = ScriptedModel(["from the other model"], info=ModelInfo("other"))
    async with Harness(unused, AskAnother(other)).session() as session:
        result = await session.run("who answers?")
    assert result.text == "from the other model"
    (requested,) = [event for event in result.events if isinstance(event, ModelRequestedEvent)]
    assert requested.model.name == "other"
    assert unused.requests == []


async def test_recorded_reply_satisfies_the_output_contract_of_the_turn() -> None:
    answer = AssistantMessage(tool_calls=(ToolCall("final_answer", {"lit": True}),))
    harness = Harness(ScriptedModel([]), Choose(answer))
    async with harness.session() as session:
        result = await session.run("is the hall lit?", output=Verdict)
    assert result.output == Verdict(lit=True)


async def test_step_limit_ends_a_turn_of_composed_steps() -> None:
    lit: list[str] = []
    loop = Choose(_light("hall"), _light("attic"), _light("cellar"))
    async with Harness(loop, Lights(lit), StepLimit(max_steps=2)).session() as session:
        result = await session.run("light the house")
    assert lit == ["hall", "attic"]
    assert [event.step for event in result.events if isinstance(event, StepStartedEvent)] == [1, 2]
    assert result.events[-1] == TurnEndedEvent(result.turn_id, TurnOutcome.MAX_STEPS)


@pytest.mark.parametrize(
    ("misuse", "error", "message"),
    [
        (_runs_a_call_the_reply_did_not_make, ValueError, "did not call 'turn_on'"),
        (_runs_a_call_twice, ValueError, "already ran in this step"),
        (_repeats_a_call_id, ValueError, "cannot repeat a tool call id"),
        (_closes_before_running_the_calls, RuntimeError, "before closing the step: turn_on"),
        (_answers_twice, RuntimeError, "A step takes one reply"),
        (_opens_the_next_step_before_closing, RuntimeError, "close it and open the next step"),
        (_closes_without_a_reply, RuntimeError, "Answer the open step"),
    ],
)
async def test_misused_step_operation_fails_the_run(
    misuse: _Misuse, error: type[Exception], message: str
) -> None:
    async with Harness(Misused(misuse), Lights([])).session() as session:
        with pytest.raises(error, match=message):
            await session.run("light the hall")
