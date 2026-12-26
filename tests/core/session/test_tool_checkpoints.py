import asyncio
from contextlib import aclosing

import pytest

from harnessed.events import ToolCallFinishedEvent, ToolExecutionFinishedEvent, UserMessageEvent
from harnessed.kernel import Scope
from harnessed.models import MemoryAssets, ToolCall, ToolResult, UserMessage
from harnessed.sessions.log import SessionLog
from tests._coordination import release_on_exit
from tests._images import inline


class HeldAssets(MemoryAssets):
    def __init__(self) -> None:
        super().__init__()
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def put(self, data, *, media_type):
        self.entered.set()
        await self.release.wait()
        return await super().put(data, media_type=media_type)


@pytest.mark.parametrize("event_type", [ToolExecutionFinishedEvent, ToolCallFinishedEvent])
async def test_cancelled_result_admission_waits_for_the_append_before_it(event_type):
    assets = HeldAssets()
    log = SessionLog("checkpoint", assets=assets)
    call = ToolCall("work", id="call") if event_type is ToolCallFinishedEvent else "call"
    receipt = event_type(call, ToolResult("finished result"))
    with release_on_exit(assets.release):
        earlier = asyncio.create_task(
            log.append(UserMessageEvent(UserMessage((inline(b"pixels"),))))
        )
        await asyncio.wait_for(assets.entered.wait(), 2)
        append = asyncio.create_task(log.append(receipt))
        await asyncio.sleep(0)
        append.cancel()
        await asyncio.sleep(0)
        assert not append.done()
    await asyncio.wait_for(earlier, 2)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(append, 2)
    assert log.events[1:] == (receipt,)


@pytest.mark.parametrize("event_type", [ToolExecutionFinishedEvent, ToolCallFinishedEvent])
async def test_result_is_admitted_before_observers_and_observers_remain_cancellable(event_type):
    observing = asyncio.Event()
    call = ToolCall("work", id="call") if event_type is ToolCallFinishedEvent else "call"
    receipt = event_type(call, ToolResult("finished result"))
    async with Scope() as scope:
        log = SessionLog("checkpoint", scope=scope)

        async def observer(event):
            assert log.events == (receipt,)
            observing.set()
            await asyncio.Event().wait()

        scope.on(event_type, observer)
        append = asyncio.create_task(log.append(receipt))
        await asyncio.wait_for(observing.wait(), 2)
        append.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(append, 2)
        assert log.events == (receipt,)


async def test_mixed_concurrent_checkpoints_publish_in_durable_log_order():
    log = SessionLog("ordered")
    events = tuple(
        ToolExecutionFinishedEvent(str(index), ToolResult("finished"))
        if index % 2
        else UserMessageEvent(UserMessage(str(index)))
        for index in range(20)
    )

    async def collect():
        received = []
        async with aclosing(log.subscribe()) as stream:
            async for event in stream:
                received.append(event)
                if len(received) == len(events):
                    break
        return tuple(received)

    collecting = asyncio.create_task(collect())
    await asyncio.sleep(0)
    await asyncio.gather(*(log.append(event) for event in events))
    assert await asyncio.wait_for(collecting, 2) == log.events
