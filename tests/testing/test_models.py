import asyncio
from dataclasses import replace

import pytest

from harnessed.errors import HarnessedError
from harnessed.models import (
    Model,
    ModelChunk,
    ModelRequest,
    ModelUsage,
    StopReason,
    ToolCall,
    ToolDefinition,
    ToolRequirement,
)
from harnessed.testing import CallbackModel, ScriptedModel, ScriptExhausted, ScriptMismatch, call


async def test_callback_model_aggregates_the_same_response_for_request_and_stream():
    closed = []
    call = ToolCall("read_file", {"path": "notes.txt"})
    usage = ModelUsage(12, 4, reasoning_tokens=2)

    async def chunks(request):
        try:
            yield ModelChunk(reasoning="plan")
            yield ModelChunk(text="read ")
            yield ModelChunk(text="notes", tool_call=call)
            yield ModelChunk(usage=usage, stop_reason=StopReason.TOOL_CALLS)
        finally:
            closed.append(model.info.name)

    model = CallbackModel(chunks)
    assert isinstance(model, Model) and isinstance(ScriptedModel([]), Model)
    request = ModelRequest(())
    response = await model.request(request)
    async with model.stream(request) as stream:
        with pytest.raises(RuntimeError, match="Finish the stream"):
            stream.response()
        assert [chunk async for chunk in stream]
        completed = stream.response()
        assert completed.message.id != response.message.id
        assert (
            replace(completed, message=replace(completed.message, id=response.message.id))
            == response
        )
        assert [chunk async for chunk in stream] == []
    assert response.message.text == "read notes" and response.message.reasoning == "plan"
    assert response.message.tool_calls == (call,)
    assert response.usage is usage and response.stop_reason is StopReason.TOOL_CALLS
    assert model.requests == [request, request] and closed == [model.info.name] * 2


async def test_callback_model_closes_a_partially_read_stream_without_a_completed_response():
    closed = asyncio.Event()

    async def chunks(request):
        try:
            yield ModelChunk(text="partial")
            await asyncio.Event().wait()
        finally:
            closed.set()

    async with CallbackModel(chunks).stream(ModelRequest(())) as stream:
        assert (await anext(stream)).text == "partial"
    assert closed.is_set()
    with pytest.raises(RuntimeError, match="Finish the stream"):
        stream.response()
    with pytest.raises(StopAsyncIteration):
        await anext(stream)


async def test_callback_model_cancellation_waits_for_generator_cleanup():
    started, closed = asyncio.Event(), asyncio.Event()

    async def chunks(request):
        try:
            started.set()
            await asyncio.Event().wait()
            yield ModelChunk(text="unreachable")
        finally:
            closed.set()

    task = asyncio.create_task(CallbackModel(chunks).request(ModelRequest(())))
    await asyncio.wait_for(started.wait(), 3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=5)
    assert closed.is_set()


async def test_callback_model_preserves_source_failures_and_closes_the_generator():
    closed = []

    async def chunks(request):
        try:
            yield ModelChunk(text="partial")
            raise ValueError("broken source")
        finally:
            closed.append(True)

    with pytest.raises(ValueError, match="broken source"):
        await CallbackModel(chunks).request(ModelRequest(()))
    assert closed == [True]


async def test_scripted_model_reports_an_exhausted_script_as_a_harnessed_error():
    model = ScriptedModel([])
    with pytest.raises(ScriptExhausted, match="ran out of responses") as raised:
        async with model.stream(ModelRequest(())):
            pytest.fail("an empty script has no response to stream")
    assert isinstance(raised.value, HarnessedError)


_SEARCH = ToolDefinition("search", "Search.", {"type": "object", "properties": {}})
_OPEN = ToolDefinition("open", "Open.", {"type": "object", "properties": {}})


@pytest.mark.parametrize(
    ("requirement", "response", "message"),
    [
        (ToolRequirement.any_tool(), "text", "requires a tool call, but the response calls none"),
        (
            ToolRequirement.no_tool(),
            call("search"),
            r"rules out tool calls, but the response calls \['search'\]",
        ),
        (
            ToolRequirement.tool("search"),
            "text",
            r"requires a call to 'search', but the response calls \[\]",
        ),
        (
            ToolRequirement.tool("search"),
            [ModelChunk(tool_call=ToolCall("search")), ModelChunk(tool_call=ToolCall("open"))],
            r"requires a call to 'search', but the response calls \['search', 'open'\]",
        ),
    ],
)
async def test_scripted_responses_that_break_the_tool_requirement_fail_the_request(
    requirement, response, message
):
    model = ScriptedModel([response])
    request = ModelRequest((), (_SEARCH, _OPEN), tool_requirement=requirement)
    with pytest.raises(ScriptMismatch, match=message) as raised:
        await model.request(request)
    assert isinstance(raised.value, HarnessedError) and isinstance(raised.value, AssertionError)


@pytest.mark.parametrize(
    ("requirement", "response"),
    [
        (ToolRequirement.auto(), "text"),
        (ToolRequirement.any_tool(), call("open")),
        (ToolRequirement.no_tool(), "text"),
        (ToolRequirement.tool("search"), call("search")),
    ],
)
async def test_scripted_responses_that_meet_the_tool_requirement_complete(requirement, response):
    model = ScriptedModel([response])
    request = ModelRequest((), (_SEARCH, _OPEN), tool_requirement=requirement)
    assert (await model.request(request)).stop_reason in (StopReason.END, StopReason.TOOL_CALLS)


async def test_callback_models_leave_the_tool_requirement_to_their_callback():
    async def chunks(request):
        yield ModelChunk(text="text")

    request = ModelRequest((), (_SEARCH,), tool_requirement=ToolRequirement.tool("search"))
    assert (await CallbackModel(chunks).request(request)).message.text == "text"
