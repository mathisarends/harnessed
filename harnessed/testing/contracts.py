import asyncio
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

from harnessed.agent import Agent
from harnessed.events import (
    ControlState,
    SessionControlChangedEvent,
    StepEndedEvent,
    StepOutcome,
    StepStartedEvent,
    TurnEndedEvent,
    TurnOutcome,
    TurnStartedEvent,
)
from harnessed.hooks import Next, PreStep, StepDecision
from harnessed.models import ModelChunk, ModelRequest, StopReason, ToolCall, ToolStatus
from harnessed.output.result import RunResult
from harnessed.plugin import Plugin
from harnessed.runtime.handles import RunHandle
from harnessed.runtime.loop import Loop
from harnessed.runtime.step_limit import StepLimit
from harnessed.sessions import SessionCommit, SessionStore, StoredMessage, StoredSession
from harnessed.tools import tool

from .models import CallbackModel, ScriptedModel, call

_DEADLINE_SECONDS = 5
_SESSION_ID = "loop-contract"
_TOOL_OUTCOMES = (TurnOutcome.COMPLETED, TurnOutcome.STOPPED, TurnOutcome.MAX_STEPS)


class LoopContract(ABC):
    """Inherit these async tests for a loop that accepts text and runs model steps.

    Implement create_loop in a test class collected by your async test runner.
    No provider, pytest fixture or credentials are required.
    """

    @abstractmethod
    def create_loop(self) -> Loop:
        """Return a fresh, unmounted recipe for each scenario."""

    async def test_independent_turns(self) -> None:
        # Supply enough replies for both budgets even when a loop revises plain text.
        model = ScriptedModel(["answer"] * 5)
        agent = Agent(model=model, loop=self.create_loop(), plugins=[StepLimit(max_steps=3)])
        async with asyncio.timeout(_DEADLINE_SECONDS), agent.session() as session:
            first = await session.submit("First question", max_steps=2)
            first_result = await first.result()
            await session.wait_until_idle()
            second = await session.submit("Second question")
            second_result = await second.result()
            await session.wait_until_idle()

        one = _assert_turn(first_result, TurnOutcome.COMPLETED)
        two = _assert_turn(second_result, TurnOutcome.COMPLETED)
        assert one.turn_id != two.turn_id, "A new input must start a new turn"
        assert (one.input_id, two.input_id) == (first.id, second.id), "Turn inputs crossed"
        assert (one.limits.max_steps, two.limits.max_steps) == (2, 3), "Step override leaked"
        assert first_result.text == second_result.text == "answer", "Expected two model answers"

    async def test_tool_calls_respect_step_limit(self) -> None:
        script = [call(_Tools.ping) for _ in range(3)]
        model = ScriptedModel(script)
        agent = Agent(model=model, loop=self.create_loop(), plugins=[_Tools()])
        async with asyncio.timeout(_DEADLINE_SECONDS), agent.session() as session:
            result = await session.run("Call ping", max_steps=2)
            await session.wait_until_idle()

        _assert_turn(result, *_TOOL_OUTCOMES)
        count = len(model.requests)
        assert 1 <= count <= 2, f"Expected one or two requests with max_steps=2, got {count}"
        assert len(result.tool_calls) == count, "Each scripted request should run ping"
        assert all(output.status is ToolStatus.OK for _, output in result.tool_calls), (
            "The scripted ping tool failed"
        )

    async def test_rejected_step_ends_turn_once(self) -> None:
        rejected: list[int] = []

        def reject(event: PreStep, _next: Next[StepDecision]) -> StepDecision:
            rejected.append(event.step)
            return StepDecision.reject()

        model = ScriptedModel([])
        agent = Agent(model=model, loop=self.create_loop())
        async with asyncio.timeout(_DEADLINE_SECONDS), agent.session() as session:
            session.scope.on(PreStep, reject)
            result = await session.run("First question")
            # The handle can resolve before a second, invalid turn.end() fails the driver.
            await session.wait_until_idle()

        _assert_turn(result, TurnOutcome.REJECTED)
        assert rejected == [1], f"Expected PreStep to reject step 1 once, got {rejected}"
        assert not model.requests, "A rejected step must not reach the model"

    async def test_cancel_active_request(self) -> None:
        model = _BlockedModel()
        agent = Agent(model=model, loop=self.create_loop())
        async with asyncio.timeout(_DEADLINE_SECONDS), agent.session() as session:
            active = await session.submit("First question")
            await _wait_for_request(active, model.started)
            queued = await session.submit("Second question")
            await active.cancel()
            assert model.closed.is_set(), "cancel() returned before the model stream closed"
            cancelled = await active.result()
            following = await queued.result()
            await session.wait_until_idle()

        _assert_turn(cancelled, TurnOutcome.ABORTED)
        assert cancelled.stop_reason is StopReason.ABORTED, "Expected an aborted run"
        steps = [e.reason for e in cancelled.events if isinstance(e, StepEndedEvent)]
        assert steps == [StepOutcome.ABORTED], f"Expected one aborted step, got {steps}"
        _assert_turn(following, TurnOutcome.COMPLETED)
        assert following.text == "ready", "Cancelling a run must preserve queued work"

    async def test_resume_with_spent_step(self) -> None:
        model = _BlockedModel()
        store = _MemoryStore()
        agent = Agent(
            model=model, loop=self.create_loop(), plugins=[_Tools(), StepLimit(max_steps=2)]
        )
        async with asyncio.timeout(_DEADLINE_SECONDS):
            async with agent.session(id=_SESSION_ID, store=store) as session:
                session.scope.on(SessionControlChangedEvent, model.release_on_pause)
                active = await session.submit("Call ping", max_steps=1)
                await _wait_for_request(active, model.started)
                await session.pause()
                start = session.last(TurnStartedEvent)
                assert start is not None, "Expected a started turn before the pause"
                assert session.last(StepEndedEvent) == StepEndedEvent(start.turn_id, 1), (
                    "The paused turn must have spent its only step"
                )

            async with agent.session(id=_SESSION_ID, store=store) as resumed:
                ends: list[TurnEndedEvent] = []
                resumed.scope.on(TurnEndedEvent, ends.append)
                await resumed.resume()
                await resumed.wait_until_idle()
                assert [end.turn_id for end in ends] == [start.turn_id], (
                    "Resume must finish the original turn exactly once"
                )
                assert ends[0].reason in _TOOL_OUTCOMES, f"Unexpected outcome {ends[0].reason}"
                assert len(model.requests) == 1, "Resume granted a fresh step budget"


def _assert_turn(result: RunResult[None], *outcomes: TurnOutcome) -> TurnStartedEvent:
    starts = [e for e in result.events if isinstance(e, TurnStartedEvent)]
    ends = [e for e in result.events if isinstance(e, TurnEndedEvent)]
    assert len(starts) == len(ends) == 1, f"Got {len(starts)} turn starts and {len(ends)} ends"
    start = starts[0]
    end = ends[0]
    assert start.turn_id == result.turn_id == end.turn_id, "Mismatched turn records"
    assert end.reason in outcomes, f"Expected one of {outcomes}, got {end.reason}"
    steps = [e for e in result.events if isinstance(e, StepStartedEvent)]
    for number, step in enumerate(steps, start=1):
        assert step == StepStartedEvent(start.turn_id, number), f"Unexpected step record {step}"
    return start


async def _wait_for_request(run: RunHandle[None], started: asyncio.Event) -> None:
    """Surface early loop failures instead of waiting for a model that will never run."""
    ready = asyncio.create_task(started.wait())
    finished = asyncio.create_task(run.result())
    try:
        await asyncio.wait((ready, finished), return_when=asyncio.FIRST_COMPLETED)
        if finished.done():
            result = finished.result()
            raise AssertionError(f"Turn ended before the model request ({result.stop_reason})")
    finally:
        # Cancelling the result waiter leaves the session-owned run in flight.
        ready.cancel()
        finished.cancel()
        await asyncio.gather(ready, finished, return_exceptions=True)


class _MemoryStore(SessionStore):
    """Keep one session between its two openings."""

    def __init__(self) -> None:
        self._messages: list[StoredMessage] = []
        self._latest: SessionCommit | None = None

    async def read(self, session_id: str) -> StoredSession | None:
        if self._latest is None or self._latest.session_id != session_id:
            return None
        messages = [message.to_json() for message in self._messages]
        return StoredSession(messages, self._latest.checkpoint.to_json())

    async def write(self, commit: SessionCommit) -> None:
        self._messages.extend(commit.messages)
        self._latest = commit


class _Tools(Plugin):
    @tool(readonly=True, description="Return a deterministic result for a tool round.")
    def ping(self) -> str:
        return "pong"


class _BlockedModel(CallbackModel):
    """Hold the first stream until cancellation or a pause request at the step boundary."""

    def __init__(self) -> None:
        super().__init__(self._chunks)
        self.started = asyncio.Event()
        self.closed = asyncio.Event()
        self._release = asyncio.Event()

    def release_on_pause(self, event: SessionControlChangedEvent) -> None:
        if event.state is ControlState.PAUSING:
            self._release.set()

    async def _chunks(self, _request: ModelRequest) -> AsyncIterator[ModelChunk]:
        if self.started.is_set():
            yield ModelChunk(text="ready")
            return
        self.started.set()
        try:
            await self._release.wait()
            yield ModelChunk(tool_call=ToolCall("ping"))
        finally:
            self.closed.set()
