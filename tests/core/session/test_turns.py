import asyncio
from dataclasses import FrozenInstanceError

import pytest

from harnessed import Agent as Application
from harnessed import Approvals, Decision, Plugin, tool
from harnessed.events import (
    ModelRequestedEvent,
    StepEndedEvent,
    StepOutcome,
    StepStartedEvent,
    ToolCallFinishedEvent,
    ToolCallRequestedEvent,
    TurnEndedEvent,
    TurnOutcome,
    TurnStartedEvent,
    UserMessageEvent,
)
from harnessed.hooks import PreStep, StepDecision
from harnessed.models import ModelChunk, ModelInfo, ModelRequest, ToolCall
from harnessed.testing import CallbackModel, ScriptedModel
from tests._audit import Audit, AuditProjection, derive_turns, roundtrip


async def test_turns_group_model_requests_and_tools_while_followups_wait_for_their_turn():
    started, release = (asyncio.Event(), asyncio.Event())

    class FeaturesPlugin(Plugin):
        @tool
        async def wait(self) -> str:
            started.set()
            await release.wait()
            return "finished"

    features = FeaturesPlugin(name="blocking-tool")

    model = ScriptedModel(
        [[ModelChunk(tool_call=ToolCall("wait"))], "corrected answer", "followup answer"]
    )
    async with Application(
        model=model, approvals=Approvals(default=Decision.ALLOW), plugins=[features]
    ).session() as agent:
        agent_audit = Audit(agent)
        await agent.submit("first task")
        await asyncio.wait_for(started.wait(), timeout=5)
        live = agent_audit.turns[-1]
        assert not live.closed and (not live.steps[-1].closed)
        assert live.steps[-1].request is model.requests[0]
        await agent.steer("focus here")
        await agent.submit("second task")
        assert len(model.requests) == 1
        release.set()
        await agent.control.join()
        turns = agent_audit.turns
        assert [len(turn.steps) for turn in turns] == [2, 1]
        assert [[step.number for step in turn.steps] for turn in turns] == [[1, 2], [1]]
        assert all(turn.closed and turn.reason == TurnOutcome.COMPLETED for turn in turns)
        steps = tuple(step for turn in turns for step in turn.steps)
        assert tuple(step.request for step in steps) == tuple(model.requests)
        assert all(step.closed and step.reason == StepOutcome.COMPLETED for step in steps)
        assert all(
            sum(isinstance(e, ModelRequestedEvent) for e in step.events) == 1 for step in steps
        )
        assert any(isinstance(e, ToolCallRequestedEvent) for e in steps[0].events)
        assert any(isinstance(e, ToolCallFinishedEvent) for e in steps[0].events)
        assert not any(isinstance(e, ToolCallRequestedEvent) for e in steps[1].events)
        first_users = [e.message.text for e in turns[0].events if isinstance(e, UserMessageEvent)]
        second_users = [e.message.text for e in turns[1].events if isinstance(e, UserMessageEvent)]
        assert first_users == ["first task", "focus here"]
        assert second_users == ["second task"]
        restored = tuple(roundtrip(event) for event in agent_audit.events)
        assert derive_turns(restored) == turns
        with pytest.raises(FrozenInstanceError):
            turns[0].steps[0].number = 2


async def test_rejected_pre_step_is_a_closed_turn_without_a_model_step():
    model = ScriptedModel([])
    async with Application(
        model=model, approvals=Approvals(default=Decision.ALLOW)
    ).session() as agent:
        agent_audit = Audit(agent)

        @agent.scope.on(PreStep)
        async def reject(event, next_):
            return StepDecision.reject()

        await agent.submit("task")
        await agent.control.join()
        turn = agent_audit.turns[-1]
        assert turn.closed and turn.reason == TurnOutcome.REJECTED and (turn.steps == ())
        assert model.requests == [] and not agent.log.inbox.next_turn


async def test_cancel_closes_the_open_step_and_turn_in_the_log():
    started = asyncio.Event()

    class WaitingModel(CallbackModel):
        def __init__(self):
            super().__init__(self._chunks)

        async def _chunks(self, request):
            started.set()
            await asyncio.Event().wait()
            yield ModelChunk(text="never")

    async with Application(
        model=WaitingModel(), approvals=Approvals(default=Decision.ALLOW)
    ).session() as agent:
        agent_audit = Audit(agent)
        await agent.submit("task")
        await asyncio.wait_for(started.wait(), timeout=5)
        await agent.abort()
        turn = agent_audit.turns[-1]
        assert turn.closed and turn.reason == TurnOutcome.ABORTED
        assert turn.steps[-1].closed and turn.steps[-1].reason == StepOutcome.ABORTED
        assert agent.status == "idle"


@pytest.mark.parametrize(
    "events",
    [
        pytest.param((TurnStartedEvent("a"), TurnStartedEvent("b")), id="second-turn-while-open"),
        pytest.param((TurnStartedEvent("a"), StepStartedEvent("b", 1)), id="step-of-another-turn"),
        pytest.param((TurnStartedEvent("a"), StepStartedEvent("a", 2)), id="skipped-first-step"),
        pytest.param((TurnStartedEvent("a"), StepEndedEvent("a", 1)), id="step-end-without-start"),
        pytest.param(
            (TurnStartedEvent("a"), StepStartedEvent("a", 1), TurnEndedEvent("a")),
            id="turn-end-with-open-step",
        ),
        pytest.param(
            (
                TurnStartedEvent("a"),
                StepStartedEvent("a", 1),
                ModelRequestedEvent(
                    ModelRequest(()), request_id="request", model=ModelInfo("test")
                ),
                ModelRequestedEvent(
                    ModelRequest(()), request_id="request", model=ModelInfo("test")
                ),
            ),
            id="repeated-model-request",
        ),
    ],
)
def test_malformed_turn_step_boundaries_are_rejected(events):
    with pytest.raises(ValueError):
        _ = AuditProjection(events).turns
