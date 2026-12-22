import asyncio

import pytest

from harnessed import Agent, Plugin, ReActLoop, hook, tool
from harnessed.events import (
    AssistantMessageEvent,
    ToolCallRequestedEvent,
    ToolExecutionFinishedEvent,
)
from harnessed.hooks import ReviewToolResult, ToolPolicy
from harnessed.models import Decision, ModelChunk, ToolCall, ToolMessage, ToolStatus
from harnessed.testing import CallbackModel

_DEADLINE_SECONDS = 5


async def test_only_the_parallel_read_prefix_overlaps_streaming():
    started = asyncio.Event()
    finished = asyncio.Event()
    executed = []
    reviewed = []

    class Tools(Plugin):
        @tool(readonly=True, parallel=True, output_limit=256)
        async def read(self, index: int) -> str:
            executed.append(index)
            if index == 0:
                started.set()
            return "x" * 1000

        @tool(parallel=True)
        async def write(self) -> str:
            assert finished.is_set()
            executed.append("write")
            return "ok"

        @hook(ReviewToolResult)
        async def review(self, event, next_):
            assert finished.is_set()
            reviewed.append(event.call.name)
            return await next_()

    async def stream(request):
        if finished.is_set():
            yield ModelChunk(text="done")
            return
        yield ModelChunk(tool_call=ToolCall("read", {"index": 0}))
        await started.wait()
        yield ModelChunk(tool_call=ToolCall("write"))
        yield ModelChunk(tool_call=ToolCall("read", {"index": 1}))
        await asyncio.sleep(0)
        assert executed == [0]
        finished.set()

    async with asyncio.timeout(_DEADLINE_SECONDS):
        result = await Agent(model=CallbackModel(stream), plugins=[Tools()]).run("go")
    assert reviewed == ["read", "write", "read"]
    assert [call.name for call, _ in result.tool_calls] == reviewed
    assert result.tool_calls[0][1].truncation is not None
    lifecycle = [
        event
        for event in result.events
        if isinstance(
            event, (AssistantMessageEvent, ToolCallRequestedEvent, ToolExecutionFinishedEvent)
        )
    ]
    assert isinstance(lifecycle[0], AssistantMessageEvent)


@pytest.mark.parametrize("error", [RuntimeError("stream failed"), asyncio.CancelledError()])
async def test_discarded_response_drains_reads_without_receipts(error):
    running = asyncio.Event()
    stopped = asyncio.Event()

    class Reading(Plugin):
        @tool(readonly=True, parallel=True)
        async def inspect(self) -> str:
            running.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
            return "unexpected"

    async def stream(request):
        yield ModelChunk(tool_call=ToolCall("inspect"))
        await running.wait()
        raise error

    async with asyncio.timeout(_DEADLINE_SECONDS):
        async with Agent(model=CallbackModel(stream), plugins=[Reading()]).session() as session:
            if isinstance(error, asyncio.CancelledError):
                result = await session.run("go")
                assert not result.completed
            else:
                with pytest.raises(type(error)):
                    await session.run("go")
            assert stopped.is_set()
            assert not any(isinstance(message, ToolMessage) for message in session.messages)


async def test_policy_denial_blocks_speculative_suffix_and_runs_policy_once():
    denied = asyncio.Event()
    end = asyncio.Event()
    policies = []

    class Restricted(Plugin):
        @tool(readonly=True, parallel=True)
        async def inspect(self, index: int) -> str:
            assert end.is_set()
            return str(index)

        @hook(ToolPolicy)
        async def policy(self, event, next_):
            policies.append(event.call.id)
            if event.call.arguments["index"] == 0:
                denied.set()
                return Decision.DENY
            return await next_()

    async def stream(request):
        if end.is_set():
            yield ModelChunk(text="done")
            return
        yield ModelChunk(tool_call=ToolCall("inspect", {"index": 0}, "first"))
        yield ModelChunk(tool_call=ToolCall("inspect", {"index": 1}, "second"))
        await denied.wait()
        await asyncio.sleep(0)
        assert policies == ["first"]
        end.set()

    async with asyncio.timeout(_DEADLINE_SECONDS):
        result = await Agent(
            model=CallbackModel(stream),
            plugins=[Restricted()],
            loop=ReActLoop(max_parallel_tools=2),
        ).run("go")
    assert policies == ["first", "second"]
    assert [value.status for _, value in result.tool_calls] == [ToolStatus.DENIED, ToolStatus.OK]
