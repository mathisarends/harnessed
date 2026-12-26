import asyncio
from contextlib import aclosing

import pytest

from harnessed.errors import StreamOverflow
from harnessed.events import (
    AssistantMessageEvent,
    InboxAddedEvent,
    InboxMode,
    InboxTarget,
    ModelRequestedEvent,
    ToolCallFinishedEvent,
    UserMessageEvent,
)
from harnessed.models import (
    AssistantMessage,
    ModelInfo,
    ModelRequest,
    ToolCall,
    ToolDefinition,
    ToolResult,
    UserMessage,
)
from harnessed.sessions.log import SessionLog, derive_messages
from harnessed.sessions.observers import LogObservers
from tests._audit import AuditProjection, roundtrip


async def test_slow_subscription_disconnects_without_affecting_other_consumers_or_the_log():
    session = SessionLog("subscribers")
    async with (
        aclosing(session.subscribe(buffer_size=2)) as slow,
        aclosing(session.subscribe(buffer_size=2)) as fast,
    ):
        slow_first = asyncio.create_task(anext(slow))
        fast_next = asyncio.create_task(anext(fast))
        await asyncio.sleep(0)
        for index in range(4):
            event = UserMessageEvent(UserMessage(str(index)))
            await session.append(event)
            assert await asyncio.wait_for(fast_next, timeout=5) == event
            if index == 0:
                assert await asyncio.wait_for(slow_first, timeout=5) == event
            if index < 3:
                fast_next = asyncio.create_task(anext(fast))
                await asyncio.sleep(0)
        with pytest.raises(StreamOverflow):
            await anext(slow)
        assert len(session.events) == 4
        assert [message.text for message in session.messages] == ["0", "1", "2", "3"]


async def test_observers_release_overflowing_and_closed_subscriptions():
    observers = LogObservers()
    async with (
        aclosing(observers.subscribe(transient=False, buffer_size=2)) as slow,
        aclosing(observers.subscribe(transient=False, buffer_size=2)) as fast,
    ):
        waiting = [asyncio.create_task(anext(stream)) for stream in (slow, fast)]
        await asyncio.sleep(0)
        assert len(observers) == 2
        for index in range(4):
            event = UserMessageEvent(UserMessage(str(index)))
            observers.notify(event)
            assert await asyncio.wait_for(waiting.pop() if index == 0 else anext(fast), 5) == event
        assert len(observers) == 1, "The overflowing subscription must be released"
        await asyncio.wait_for(waiting.pop(), 5)
    assert len(observers) == 0


async def test_user_message_atomically_claims_its_inbox_identity():
    session = SessionLog("atomic-input")
    message = UserMessage("input")
    await session.append(InboxAddedEvent(message, InboxTarget.NEXT_TURN, InboxMode.FOLLOWUP))
    await session.append(UserMessageEvent(message))
    assert not session.inbox.pending
    assert session.messages == (message,)
    replay = AuditProjection(session.events)
    assert replay.messages == (message,) and (not replay.inbox.pending)


def test_event_json_roundtrip_includes_requests_and_frozen_tool_data():
    call = ToolCall("nested", {"items": [{"a": 1}]}, id="call")
    events = (
        AssistantMessageEvent(AssistantMessage(tool_calls=(call,)), request_id="request"),
        ModelRequestedEvent(
            ModelRequest(
                (UserMessage("hello"),),
                (ToolDefinition("nested", "description", {"type": "object", "properties": {}}),),
            ),
            request_id="request",
            model=ModelInfo("test"),
        ),
        ToolCallFinishedEvent(call, ToolResult("ok")),
    )
    restored = tuple(roundtrip(e) for e in events)
    assert restored == events
    assert derive_messages(restored) == derive_messages(events)
