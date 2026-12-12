import random

import pytest

from harnessed.events import Approval, ControlState, InboxMode, Message, Model, Session, Step, Turn
from harnessed.events import Inbox as InboxEvents
from harnessed.models import (
    AssistantMessage,
    Decision,
    ModelInfo,
    ModelRequest,
    ToolCall,
    UserMessage,
)
from harnessed.sessions.log import SessionLog, derive_messages, derive_requests
from harnessed.sessions.projections.approvals import ApprovalState
from harnessed.sessions.projections.control import RunControl
from harnessed.sessions.projections.inbox import Inbox
from tests._audit import derive_turns


@pytest.mark.parametrize("seed", range(12))
async def test_incremental_snapshots_equal_full_folds_for_generated_valid_logs(seed):
    rng = random.Random(seed)
    session = SessionLog(f"generated-{seed}")
    prefix = []
    snapshots = []

    async def append(event):
        await session.append(event)
        prefix.append(event)
        assert session.inbox == Inbox(prefix)
        assert session.approvals.pending == ApprovalState(prefix).pending
        assert session.control == RunControl(prefix)
        assert session.turns == derive_turns(session.events)
        assert session.requests == derive_requests(session.events)
        assert session.messages == derive_messages(prefix)
        assert session.messages is session.messages
        assert session.events is session.events
        snapshots.append(
            (tuple(prefix), Inbox(prefix), ApprovalState(prefix), derive_turns(prefix))
        )

    for turn in range(5):
        message = UserMessage(f"Task {turn}", id=f"input-{turn}")
        await append(InboxEvents.AddedEvent.create(message, InboxMode.FOLLOWUP))
        await append(Turn.StartedEvent(str(turn), message.id))
        await append(Message.UserEvent(message))
        for step in range(1, rng.randint(2, 5)):
            await append(Step.StartedEvent(str(turn), step))
            await append(
                Model.RequestedEvent(
                    ModelRequest(session.messages), request_id="request", model=ModelInfo("test")
                )
            )
            call = ToolCall(f"tool-{rng.randrange(3)}", id=f"call-{turn}-{step}")
            request = Approval.RequestedEvent(f"approval-{turn}-{step}", call, "test", "generated")
            await append(request)
            answer = rng.choice([Decision.ALLOW, Decision.DENY])
            remember = answer is Decision.ALLOW and rng.choice([True, False])
            await append(Approval.ResolvedEvent(request.request_id, answer, remember=remember))
            assert session.latest_approval(call.id).decision == answer
            if remember and rng.choice([True, False]):
                await append(Approval.RevokedEvent(request.request_id))
            await append(Message.AssistantEvent(AssistantMessage("reply"), request_id="request"))
            await append(Step.EndedEvent(str(turn), step))
        await append(Turn.EndedEvent(str(turn)))
        await append(
            Session.ControlChangedEvent(
                rng.choice([ControlState.ACTIVE, ControlState.PAUSED, ControlState.STOPPED])
            )
        )

    for events, inbox, approvals, turns in snapshots:
        assert inbox == Inbox(events) and approvals == ApprovalState(events)
        assert turns == derive_turns(events)


async def test_projection_validation_failure_does_not_advance_log_or_state():
    session = SessionLog("invalid-transition")
    original = session.events, session.inbox, session.approvals, session.control
    with pytest.raises(ValueError, match="unknown inbox"):
        await session.append(InboxEvents.RemovedEvent("absent"))
    assert (session.events, session.inbox, session.approvals, session.control) == original
    assert session.last(InboxEvents.RemovedEvent) is None


async def test_last_and_since_indexes_match_the_log_suffix():
    session = SessionLog("indexes")
    assert session.last(Turn.StartedEvent) is None and session.since(Turn.StartedEvent) == ()
    start = Turn.StartedEvent("turn")
    message = Message.UserEvent(UserMessage("hello"))
    await session.append(start)
    before = session.events
    await session.append(message)
    assert session.last(Turn.StartedEvent) is start and session.since(Turn.StartedEvent) == (
        message,
    )
    assert before == (start,)
