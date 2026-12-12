import asyncio
import json

import pytest

from harnessed import Agent as Application
from harnessed import Approvals, Decision, Plugin, ReActLoop, StepLimit, tool
from harnessed.errors import OutputTokenLimit
from harnessed.events import InboxAddedEvent, InboxMode, TextDeltaEvent
from harnessed.events.codec import builtin_codec
from harnessed.events.stream import TurnResultEvent
from harnessed.events.turn import TurnLimits
from harnessed.models import (
    AssistantMessage,
    ModelChunk,
    ModelResponse,
    ModelUsage,
    StopReason,
    TokenLimitBehavior,
    ToolCall,
    user,
)
from harnessed.testing import CallbackModel, ScriptedModel
from tests._audit import Audit
from tests._coordination import release_on_exit

_TURN_TIMEOUT_SECONDS = 5


class TwoTurns(CallbackModel):
    def __init__(self):
        super().__init__(self._chunks)
        self.started = [asyncio.Event(), asyncio.Event()]
        self.release = [asyncio.Event(), asyncio.Event()]
        self.index = 0

    async def _chunks(self, request):
        index = self.index
        self.index += 1
        self.started[index].set()
        await self.release[index].wait()
        yield ModelChunk(text=f"reply {index + 1}")
        yield ModelChunk(usage=ModelUsage(10 + index, 2), stop_reason=StopReason.END)


async def test_concurrent_runs_return_their_own_text_usage_and_turn_without_waiting_for_idle():
    model = TwoTurns()
    async with Application(
        model=model, approvals=Approvals(default=Decision.ALLOW)
    ).session() as session:
        queued = asyncio.Event()

        @session.scope.on(InboxAddedEvent)
        def sent(event):
            if event.message.text == "second":
                queued.set()

        first = asyncio.create_task(session.run("first"))
        with release_on_exit(*model.release):
            await asyncio.wait_for(model.started[0].wait(), timeout=_TURN_TIMEOUT_SECONDS)
            second = asyncio.create_task(session.run("second"))
            await asyncio.wait_for(queued.wait(), timeout=_TURN_TIMEOUT_SECONDS)
            model.release[0].set()
            await asyncio.wait_for(model.started[1].wait(), timeout=_TURN_TIMEOUT_SECONDS)
            one = await asyncio.wait_for(asyncio.shield(first), timeout=1)
            assert not second.done()
            assert one.text == "reply 1" and one.usage.total_tokens == 12
            assert one.stop_reason == "end"
            assert [message.text for message in one.messages] == ["first", "reply 1"]
        two = await asyncio.wait_for(second, timeout=5)
        assert two.text == "reply 2" and two.usage.total_tokens == 13
        assert two.turn_id != one.turn_id


async def test_stream_ends_with_its_turn_and_does_not_emit_the_following_turn():
    model = TwoTurns()
    async with Application(
        model=model, approvals=Approvals(default=Decision.ALLOW)
    ).session() as session:

        async def collect():
            async with session.stream("first") as run_stream:
                return [event async for event in run_stream]

        streaming = asyncio.create_task(collect())
        with release_on_exit(*model.release):
            await asyncio.wait_for(model.started[0].wait(), timeout=_TURN_TIMEOUT_SECONDS)
            await session.submit("second")
            model.release[0].set()
            await asyncio.wait_for(model.started[1].wait(), timeout=_TURN_TIMEOUT_SECONDS)
            events = await asyncio.wait_for(asyncio.shield(streaming), timeout=1)
            assert (
                "".join(event.text for event in events if isinstance(event, TextDeltaEvent))
                == "reply 1"
            )
            assert isinstance(events[-1], TurnResultEvent)
            assert events[-1].result.text == "reply 1"
        await asyncio.wait_for(session.control.join(), timeout=_TURN_TIMEOUT_SECONDS)


@pytest.mark.parametrize(
    "policy,reason,text,requests",
    [
        (TokenLimitBehavior.ACCEPT, StopReason.MAX_TOKENS, "partial", 1),
        (TokenLimitBehavior.CONTINUE, StopReason.END, "complete", 2),
    ],
)
async def test_max_token_policy_accepts_partial_output_or_continues(
    policy: TokenLimitBehavior, reason: StopReason, text: str, requests: int
) -> None:
    partial = ModelResponse(AssistantMessage("partial"), stop_reason=StopReason.MAX_TOKENS)
    model = ScriptedModel([partial, "complete"])
    result = await Application(model=model, loop=ReActLoop(on_max_tokens=policy)).run("task")
    assert result.stop_reason is reason
    assert result.completed is (reason is StopReason.END)
    assert result.text == text
    assert len(model.requests) == requests


async def test_max_token_failure_closes_the_turn_without_retrying() -> None:
    partial = ModelResponse(AssistantMessage("partial"), stop_reason=StopReason.MAX_TOKENS)
    model = ScriptedModel([partial, "unexpected retry"])
    loop = ReActLoop(on_max_tokens=TokenLimitBehavior.FAIL)
    async with Application(model=model, loop=loop).session() as session:
        session_audit = Audit(session)
        with pytest.raises(OutputTokenLimit, match="output token limit"):
            await session.run("task")
        assert session_audit.turns[-1].closed
        assert len(model.requests) == 1


async def test_step_limit_takes_precedence_over_the_last_model_finish_reason():
    partial = ModelResponse(AssistantMessage("partial"), stop_reason=StopReason.MAX_TOKENS)
    result = await Application(
        model=ScriptedModel([partial]),
        plugins=[StepLimit(max_steps=1)],
        loop=ReActLoop(on_max_tokens=TokenLimitBehavior.CONTINUE),
    ).run("task")
    assert result.stop_reason is StopReason.MAX_STEPS
    assert not result.completed


class Looping(Plugin):
    @tool(readonly=True)
    async def look(self) -> str:
        return "seen"


def _tool_steps(count: int) -> list[list[ModelChunk]]:
    step = [ModelChunk(tool_call=ToolCall("look")), ModelChunk(usage=ModelUsage(10, 2))]
    return [list(step) for _ in range(count)]


async def test_per_run_step_limit_overrides_the_agent_default_for_one_turn():
    model = ScriptedModel([*_tool_steps(2), *_tool_steps(32), "done"])
    async with Application(model=model, plugins=[Looping()]).session() as session:
        limited = await session.run("task", max_steps=2)
        assert limited.stop_reason is StopReason.MAX_STEPS
        assert not limited.completed
        assert len(model.requests) == 2
        unlimited = await session.run("again")
        assert unlimited.completed and unlimited.text == "done"
        assert len(model.requests) == 2 + 33


async def test_token_budget_stops_before_the_step_that_would_exceed_it():
    model = ScriptedModel([*_tool_steps(3), "done"])
    async with Application(model=model, plugins=[Looping()]).session() as session:
        session_audit = Audit(session)
        result = await session.run("task", token_budget=20)
        assert result.stop_reason is StopReason.TOKEN_BUDGET
        assert not result.completed
        assert len(model.requests) == 2
        start = session_audit.turns[-1].start
        assert start.limits == TurnLimits(token_budget=20)
        restored = builtin_codec().decode(json.loads(json.dumps(builtin_codec().encode(start))))
        assert restored == start


async def test_invalid_limits_fail_before_queueing_and_only_new_turns_carry_limits():
    async with Application(model=ScriptedModel([])).session() as session:
        session_audit = Audit(session)
        for limits in ({"max_steps": 0}, {"token_budget": True}):
            with pytest.raises(ValueError):
                await session.run("task", **limits)
        assert not session_audit.events
    with pytest.raises(ValueError, match="limits"):
        InboxAddedEvent.create(user("look"), InboxMode.STEER, limits=TurnLimits(max_steps=1))
