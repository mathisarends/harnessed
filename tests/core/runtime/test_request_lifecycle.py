import asyncio

import pytest

from harnessed import Agent, Approvals, Decision, Plugin, hook, tool
from harnessed.errors import ContextLengthExceeded
from harnessed.events import Message, Model, ModelRequestOutcome, Tool
from harnessed.models import ModelChunk, ModelRequest, ModelUsage, ToolCall, ToolStatus
from harnessed.testing import CallbackModel, ScriptedModel
from tests._audit import Audit

_EXECUTION_TIMEOUT_SECONDS = 3


def completions(events, request_id):
    return [
        event
        for event in events
        if isinstance(event, Message.AssistantEvent | Model.RequestFailedEvent)
        and event.request_id == request_id
    ]


async def test_response_and_usage_share_the_request_identity():
    async with Agent(model=ScriptedModel(["done", "again"])).session() as session:
        session_audit = Audit(session)
        assert session.model_request_count == 0
        await session.run("first")
        await session.run("second")
        assert session.model_request_count == 2
        requests = [
            event for event in session_audit.events if isinstance(event, Model.RequestedEvent)
        ]
        assert len({event.request_id for event in requests}) == 2
        for event in requests:
            assert session.log.request(event.request_id) is None
            assert len(completions(session_audit.events, event.request_id)) == 1
            usage = [
                item
                for item in session_audit.events
                if isinstance(item, Model.UsageRecordedEvent)
                and item.request_id == event.request_id
            ]
            assert len(usage) == 1
        assert session.log.request("missing") is None


@pytest.mark.parametrize(
    "error,outcome",
    [
        (ValueError("failure"), ModelRequestOutcome.FAILED),
        (ContextLengthExceeded("too long"), ModelRequestOutcome.CONTEXT_EXCEEDED),
    ],
)
async def test_model_failure_closes_the_request(error, outcome):
    async def respond(request: ModelRequest):
        raise error
        yield ModelChunk()

    async with Agent(model=CallbackModel(respond)).session() as session:
        session_audit = Audit(session)
        with pytest.raises(type(error)):
            await session.run("fail")
        requested = session.last(Model.RequestedEvent)
        (terminal,) = completions(session_audit.events, requested.request_id)
        assert isinstance(terminal, Model.RequestFailedEvent)
        assert terminal.outcome is outcome
        assert session.model_request_count == 1


@pytest.mark.parametrize(
    "partial,terminal_type,expected_usage",
    [(False, Model.RequestFailedEvent, []), (True, Message.AssistantEvent, [ModelUsage(5)])],
)
async def test_abort_closes_request_once_with_or_without_partial_output(
    partial, terminal_type, expected_usage
):
    entered = asyncio.Event()

    async def respond(request: ModelRequest):
        if partial:
            yield ModelChunk(text="partial", usage=ModelUsage(5))
        entered.set()
        await asyncio.Event().wait()
        yield ModelChunk()

    async with Agent(model=CallbackModel(respond)).session() as session:
        session_audit = Audit(session)
        await session.submit("start")
        await asyncio.wait_for(entered.wait(), 3)
        await session.abort()
        assert session.model_request_count == 1
        requested = session.last(Model.RequestedEvent)
        (terminal,) = completions(session_audit.events, requested.request_id)
        assert isinstance(terminal, terminal_type)
        usage = [e for e in session_audit.events if isinstance(e, Model.UsageRecordedEvent)]
        assert [e.usage for e in usage] == expected_usage
        assert all(e.request_id == requested.request_id for e in usage)
        if isinstance(terminal, Message.AssistantEvent):
            assert terminal.interrupted and terminal.message.text == "partial"
        else:
            assert terminal.outcome is ModelRequestOutcome.CANCELLED


async def test_request_observer_failure_closes_committed_request():
    class BrokenObserver(Plugin):
        @hook(Model.RequestedEvent)
        async def fail(self, event: Model.RequestedEvent) -> None:
            raise ValueError("observer failed")

    async with Agent(model=ScriptedModel([]), plugins=[BrokenObserver()]).session() as session:
        session_audit = Audit(session)
        with pytest.raises(ValueError, match="observer failed"):
            await session.run("fail")
        requested = session.last(Model.RequestedEvent)
        (terminal,) = completions(session_audit.events, requested.request_id)
        assert terminal.outcome is ModelRequestOutcome.FAILED


@pytest.mark.parametrize(
    "timeout_seconds,expected",
    [(0.01, ToolStatus.TIMEOUT), (None, ToolStatus.CANCELLED)],
)
async def test_tool_timeout_and_cancel_always_write_one_execution_receipt(
    timeout_seconds, expected
):
    entered = asyncio.Event()

    class Tools(Plugin):
        @tool(timeout_seconds=timeout_seconds)
        async def wait(self) -> str:
            entered.set()
            await asyncio.Event().wait()
            return "done"

    model = ScriptedModel([[ModelChunk(tool_call=ToolCall("wait"))], "done"])
    async with Agent(
        model=model, approvals=Approvals(default=Decision.ALLOW), plugins=[Tools()]
    ).session() as session:
        session_audit = Audit(session)
        async with asyncio.timeout(_EXECUTION_TIMEOUT_SECONDS):
            run = await session.submit("start")
            await entered.wait()
            if timeout_seconds is None:
                await session.abort()
            await run.result()
        started = [e for e in session_audit.events if isinstance(e, Tool.ExecutionStartedEvent)]
        finished = [e for e in session_audit.events if isinstance(e, Tool.ExecutionFinishedEvent)]
        assert len(started) == len(finished) == 1
        assert started[0].call_id == finished[0].call_id
        assert finished[0].result.status is expected
