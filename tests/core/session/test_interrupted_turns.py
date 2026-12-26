import asyncio
import re
from collections import Counter
from contextlib import aclosing

import pytest
from pydantic import BaseModel

from harnessed import Agent, Approvals, Decision, Plugin, ReActLoop, hook, tool
from harnessed.errors import OutputValidationError, SessionStateError
from harnessed.events import (
    ApprovalNeededEvent,
    AssistantMessageEvent,
    ModelRequestedEvent,
    OutputValidationFailedEvent,
    SessionControlChangedEvent,
    SessionStatus,
    ToolCallFinishedEvent,
    TurnEndedEvent,
    TurnOutcome,
    TurnStartedEvent,
)
from harnessed.hooks import CallTools, DecideStep, Next, ReviewToolResult, StepAction
from harnessed.models import (
    AssistantMessage,
    ModelChunk,
    ToolCall,
    ToolMessage,
    ToolResult,
    ToolStatus,
    UserMessage,
)
from harnessed.testing import CallbackModel, ScriptedModel
from harnessed.tools import ToolChain
from tests._commits import CommitRecorder
from tests._crashes import WAIT_SECONDS, CrashingStore, ProcessDied, finish


class World(Plugin):
    def __init__(
        self, runs: Counter[str], hang: str | None = None, blocked: asyncio.Event | None = None
    ) -> None:
        super().__init__()
        self.runs = runs
        self.hang = hang
        self.blocked = blocked if blocked is not None else asyncio.Event()

    async def _act(self, name: str) -> str:
        self.runs[name] += 1
        if self.hang == name:
            self.blocked.set()
            await asyncio.Event().wait()
        return f"{name} done"

    @tool(readonly=True)
    async def look(self) -> str:
        return await self._act("look")

    @tool
    async def send(self) -> str:
        return await self._act("send")

    @tool
    async def log(self) -> str:
        return await self._act("log")

    @tool(chain=ToolChain.STOP_AFTER)
    async def finish(self) -> str:
        return await self._act("finish")


def batch(*names: str) -> list[ModelChunk]:
    return [ModelChunk(tool_call=ToolCall(name, id=f"{name}-call")) for name in names]


def agent(model, runs, **options) -> Agent:
    return Agent(model=model, plugins=[World(runs)], **options)


async def crash(opened: Agent, store: CrashingStore, reached: asyncio.Event, **options) -> None:
    async with opened.session(id="s", store=store) as session:
        await session.submit("go", **options)
        await asyncio.wait_for(reached.wait(), WAIT_SECONDS)
        store.die()
    store.restart()


async def crash_inside(name: str, model, runs, store: CrashingStore) -> None:
    blocked = asyncio.Event()
    await crash(Agent(model=model, plugins=[World(runs, name, blocked)]), store, blocked)


def answers(session) -> dict[str, ToolMessage]:
    results = [message for message in session.messages if isinstance(message, ToolMessage)]
    calls = [
        call.id
        for message in session.messages
        if isinstance(message, AssistantMessage)
        for call in message.tool_calls
    ]
    assert [result.tool_call_id for result in results] == calls
    return {result.tool_call_id: result for result in results}


async def test_reopening_waits_for_resume_and_calls_no_model():
    runs, store = Counter(), CrashingStore()
    model = ScriptedModel([batch("send"), "finished"])
    await crash_inside("send", model, runs, store)
    async with agent(model, runs).session(id="s", store=store) as session:
        assert session.status is SessionStatus.PAUSED
        turn = session.log.current_turn()
        assert turn.events == session.events
        assert turn.steps[-1].events == session.events
        assert turn.steps[-1].response == session.messages[-1]
        assert session.last(TurnStartedEvent) is None
        assert session.last(ModelRequestedEvent) is None
        assert session.last(AssistantMessageEvent) is None
        assert session.log.requests == ()
        assert session.model_request_count == len(model.requests) == 1
        with pytest.raises(SessionStateError, match=r"call resume\(\)"):
            await session.run("next")
        await finish(session)
        assert session.messages[-1].text == "finished"
        ended = session.last(TurnEndedEvent)
        assert ended is not None and ended.reason is TurnOutcome.COMPLETED


@pytest.mark.parametrize(
    ("name", "executions", "text", "status"),
    [
        ("look", 2, r"^look done$", ToolStatus.OK),
        ("send", 1, "outcome is unknown", ToolStatus.UNKNOWN),
    ],
)
async def test_only_a_readonly_call_with_an_unknown_outcome_runs_again(
    name, executions, text, status
):
    runs, store = Counter(), CrashingStore()
    model = ScriptedModel([batch(name), "finished"])
    await crash_inside(name, model, runs, store)
    async with agent(model, runs).session(id="s", store=store) as session:
        await finish(session)
        result = answers(session)[f"{name}-call"]
        assert runs[name] == executions
        assert re.search(text, result.text)
        assert result.status is status


async def test_a_batch_continues_at_the_call_that_was_running():
    runs, store = Counter(), CrashingStore()
    model = ScriptedModel([batch("look", "send", "log"), "finished"])
    await crash_inside("send", model, runs, store)
    async with agent(model, runs).session(id="s", store=store) as session:
        await finish(session)
        results = answers(session)
    assert (runs["look"], runs["send"], runs["log"]) == (1, 1, 1)
    assert results["look-call"].text == "look done" and results["log-call"].text == "log done"
    assert "outcome is unknown" in results["send-call"].text


async def test_resume_continues_a_local_batch_without_reselecting_or_repeating_a_write():
    class LocalBatch(Plugin):
        @hook(DecideStep)
        async def select(self, event: DecideStep, next_: Next[StepAction]) -> StepAction:
            if event.step == 1:
                return CallTools(
                    (ToolCall("look", id="a"), ToolCall("send", id="b"), ToolCall("log", id="c"))
                )
            return await next_()

    runs, store, blocked = Counter(), CrashingStore(), asyncio.Event()
    model = ScriptedModel(["finished"])
    opened = Agent(model=model, plugins=[World(runs, "send", blocked), LocalBatch()])
    await crash(opened, store, blocked)
    async with agent(model, runs).session(id="s", store=store) as session:
        assert session.model_request_count == 0
        assert session.log.current_turn().steps[-1].attempt is None
        await finish(session)
        results = answers(session)
        assert session.model_request_count == len(model.requests) == 1
        assert session.messages[-1].text == "finished"
    assert runs == {"look": 1, "send": 1, "log": 1}
    assert results["a"].text == "look done"
    assert results["b"].status is ToolStatus.UNKNOWN
    assert results["c"].text == "log done"


async def test_a_second_interruption_keeps_the_same_rules():
    runs, store = Counter(), CrashingStore()
    model = ScriptedModel([batch("look", "send"), "finished"])
    await crash_inside("look", model, runs, store)
    blocked = asyncio.Event()
    reopened = Agent(model=model, plugins=[World(runs, "look", blocked)])
    async with reopened.session(id="s", store=store) as session:
        await session.resume()
        await asyncio.wait_for(blocked.wait(), WAIT_SECONDS)
        store.die()
    store.restart()
    async with agent(model, runs).session(id="s", store=store) as session:
        await finish(session)
        assert answers(session)["look-call"].text == "look done"
    assert (runs["look"], runs["send"]) == (3, 1)


async def test_an_open_approval_is_asked_again_before_the_call_runs():
    runs, store = Counter(), CrashingStore()
    model = ScriptedModel([batch("send"), "finished"])
    asking = {"approvals": Approvals(default=Decision.ASK)}

    opened = agent(model, runs, **asking)
    async with (
        opened.session(id="s", store=store) as session,
        session.stream("go") as events,
    ):
        async for event in events:
            if isinstance(event, ApprovalNeededEvent):
                store.die()
                break
    store.restart()
    async with agent(model, runs, **asking).session(id="s", store=store) as session:
        assert not session.approvals.pending
        asked = []

        async def allow() -> None:
            async with aclosing(session.subscribe(transient=True)) as events:
                async for event in events:
                    if isinstance(event, ApprovalNeededEvent):
                        asked.append(event.call.id)
                        await session.approvals.allow(event.request_id)
                        return

        async with session.approvals.responder(), asyncio.TaskGroup() as tasks:
            tasks.create_task(allow())
            await asyncio.sleep(0)
            await finish(session)
        assert asked == ["send-call"] and runs["send"] == 1
        assert answers(session)["send-call"].text == "send done"


async def test_an_interrupted_model_call_is_repeated_without_using_up_a_step():
    started, store, requests = asyncio.Event(), CrashingStore(), []

    async def respond(request):
        requests.append(request)
        if len(requests) == 1:
            started.set()
            await asyncio.Event().wait()
        yield ModelChunk(text="finished")

    opened = Agent(model=CallbackModel(respond))
    await crash(opened, store, started, max_steps=1)
    async with opened.session(id="s", store=store) as session:
        await finish(session)
        assert [message.text for message in session.messages] == ["go", "finished"]
    assert len(requests) == 2


async def test_a_recorded_result_is_reviewed_instead_of_repeated():
    runs, store, reviews = Counter(), CrashingStore(), []
    reviewing = asyncio.Event()

    class Review(Plugin):
        @hook(ReviewToolResult)
        async def review(self, event: ReviewToolResult, next_: Next[ToolResult]) -> ToolResult:
            reviews.append(event.result.text)
            if len(reviews) == 1:
                reviewing.set()
                await asyncio.Event().wait()
            result = await next_()
            return ToolResult(f"reviewed {result.text}")

    model = ScriptedModel([batch("send"), "finished"])
    opened = Agent(model=model, plugins=[World(runs), Review()])
    await crash(opened, store, reviewing)
    async with opened.session(id="s", store=store) as session:
        await finish(session)
        assert answers(session)["send-call"].text == "reviewed send done"
    assert runs["send"] == 1 and reviews == ["send done"] * 2


async def test_a_chain_that_already_ended_skips_the_remaining_calls():
    runs = Counter()
    store = CrashingStore()
    model = ScriptedModel([batch("finish", "send"), "finished"])
    async with agent(model, runs).session(id="s", store=store) as session:

        def stop(event: ToolCallFinishedEvent) -> None:
            store.die()

        session.scope.on(ToolCallFinishedEvent, stop)
        await session.run("go")
    store.restart()
    model = ScriptedModel(["finished"])
    async with agent(model, runs).session(id="s", store=store) as session:
        await finish(session)
        assert answers(session)["send-call"].status is ToolStatus.SKIPPED
    assert (runs["finish"], runs["send"]) == (1, 0)


async def test_queued_input_waits_for_resume():
    store = CrashingStore(writes=1)
    model = ScriptedModel(["finished"])
    async with Agent(model=model).session(id="s", store=store) as session:
        with pytest.raises(ProcessDied):
            await session.run("go")
    store.restart()
    async with Agent(model=model).session(id="s", store=store) as session:
        assert session.status is SessionStatus.PAUSED and len(session.inbox.pending) == 1
        await finish(session)
        assert [message.text for message in session.messages] == ["go", "finished"]


async def test_resume_is_harmless_when_nothing_was_interrupted():
    store = CommitRecorder(documents=True)
    model = ScriptedModel(["one", "two"])
    for text in ("first", "second"):
        async with Agent(model=model).session(id="s", store=store) as session:
            assert session.status is SessionStatus.IDLE
            await session.resume()
            await session.run(text)
    changes = [e for e in store.events("s") if isinstance(e, SessionControlChangedEvent)]
    assert changes == [] and len(model.requests) == 2


class Report(BaseModel):
    summary: str


@pytest.mark.parametrize(
    ("recorded", "answered", "corrections"),
    [
        pytest.param("good", {"good"}, 0, id="accepted-output"),
        pytest.param("bad", {"good", "bad"}, 1, id="rejected-output"),
    ],
)
async def test_a_recorded_output_verdict_is_not_counted_twice(recorded, answered, corrections):
    good = ToolCall("final_answer", {"summary": "fine"}, id="good")
    outputs = {"good": good, "bad": ToolCall("final_answer", {"summary": 3}, id="bad")}
    store = CrashingStore()
    first = ScriptedModel([[ModelChunk(tool_call=outputs[recorded])], "unused", "unused"])
    async with Agent(model=first).session(id="s", store=store) as session:

        def stop(event: ToolCallFinishedEvent) -> None:
            store.die()

        session.scope.on(ToolCallFinishedEvent, stop)
        await session.submit("report", output=Report)
        await asyncio.wait_for(store.died.wait(), WAIT_SECONDS)
    store.restart()
    second = ScriptedModel([[ModelChunk(tool_call=good)]])
    opening = Agent(model=second).session(id="s", store=store, restore_outputs=[Report])
    async with opening as session:
        await finish(session)
        ended = session.last(TurnEndedEvent)
        assert ended is not None and ended.reason is TurnOutcome.COMPLETED
        assert set(answers(session)) == answered
    assert len(second.requests) == corrections


async def test_an_interrupted_correction_keeps_the_turn_retry_limit():
    store = CrashingStore()
    bad = [ModelChunk(tool_call=ToolCall("final_answer", {"summary": 3}))]
    good = [ModelChunk(tool_call=ToolCall("final_answer", {"summary": "done"}))]
    first = ScriptedModel([bad, good])

    def interrupt_retry(event: ModelRequestedEvent) -> None:
        if event.attempt == 2:
            store.die()

    async with Agent(model=first).session(id="s", store=store) as session:
        session.scope.on(ModelRequestedEvent, interrupt_retry)
        await session.run("report", output=Report)
    store.restart()
    second = ScriptedModel([bad, good])
    opened = Agent(model=second, loop=ReActLoop(output_retries=1))
    async with opened.session(id="s", store=store, restore_outputs=[Report]) as session:
        with pytest.raises(OutputValidationError, match="retry limit"):
            await finish(session)
        assert len(second.requests) == 1
        failure = session.last(OutputValidationFailedEvent)
        assert failure is not None and failure.attempt == 2


async def _survive(writes: int) -> tuple[Counter[str], bool]:

    async def respond(request):
        answered = sum(isinstance(message, ToolMessage) for message in request.messages)
        if answered < 5:
            names = ("look", "send", "log") if answered == 0 else ("look", "send")
            for name in names:
                yield ModelChunk(tool_call=ToolCall(name, id=f"{name}-{answered}"))
        else:
            yield ModelChunk(text="finished")

    runs, store = Counter(), CrashingStore(writes=writes)
    opened = agent(CallbackModel(respond), runs)
    crashed = False
    async with opened.session(id="s", store=store) as session:
        try:
            await session.run("go", max_steps=3)
        except ProcessDied:
            crashed = True
    store.restart()
    async with opened.session(id="s", store=store) as session:
        await finish(session)
        answers(session)
        assert session.messages[-1].text == "finished"
        assert sum(isinstance(item, UserMessage) for item in session.messages) == 1
    return runs, crashed


async def test_a_crash_after_any_commit_finishes_the_turn_without_repeating_effects():
    writes = 1
    while True:
        runs, crashed = await _survive(writes)
        assert runs["send"] == 2 and runs["log"] == 1, writes
        if not crashed:
            break
        writes += 1
    assert writes > 10
