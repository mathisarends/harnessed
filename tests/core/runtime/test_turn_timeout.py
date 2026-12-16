import asyncio
from collections.abc import AsyncIterator

import pytest

from harnessed import Agent, Limits, Plugin, tool
from harnessed.events import TurnEndedEvent, TurnOutcome
from harnessed.models import ModelChunk, ModelRequest, StopReason, ToolCall
from harnessed.testing import CallbackModel
from tests._clock import AdvancingClock
from tests._commits import CommitRecorder
from tests._crashes import CrashingStore

_ALLOWANCE_SECONDS = 60.0
# Waits are bounded on the patched clock, so each guard exceeds the time it advances.
_GUARD_SECONDS = 120.0


class Signals:
    """Events of the running test; each test binds new ones to its event loop."""

    entered = asyncio.Event()
    release = asyncio.Event()


class Work(Plugin):
    @tool(readonly=True)
    async def work(self) -> str:
        Signals.entered.set()
        await Signals.release.wait()
        return "worked"


class Hold(Plugin):
    """A write that is still running when the process dies."""

    @tool
    async def hold(self) -> str:
        Signals.entered.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


@pytest.fixture
async def clock(monkeypatch: pytest.MonkeyPatch) -> AdvancingClock:
    Signals.entered = asyncio.Event()
    Signals.release = asyncio.Event()
    loop = asyncio.get_running_loop()
    advancing = AdvancingClock(loop)
    # Deadlines follow the advanced clock; the offset keeps real time moving too.
    monkeypatch.setattr(loop, "time", advancing.time)
    return advancing


def _model(clock: AdvancingClock, *steps: tuple[float, ModelChunk]) -> CallbackModel:
    """Each step advances the clock by its seconds, then answers with its chunk."""
    script = list(steps)

    async def respond(request: ModelRequest) -> AsyncIterator[ModelChunk]:
        seconds, chunk = script.pop(0)
        await clock.advance(seconds)
        yield chunk

    return CallbackModel(respond)


async def _finish(session) -> None:
    await session.resume()
    async with asyncio.timeout(_GUARD_SECONDS):
        await session.wait_until_idle()


def _call(name: str) -> ModelChunk:
    return ModelChunk(tool_call=ToolCall(name))


async def _crash_with_spent_time(store: CrashingStore, clock: AdvancingClock) -> None:
    """Spend 50 seconds of the allowance, commit them and let the process die."""
    first = Agent(
        model=_model(clock, (50, _call("hold"))),
        limits=Limits(timeout_seconds=_ALLOWANCE_SECONDS),
        plugins=[Hold()],
    )
    async with first.session(id="case", store=store) as session:
        await session.submit("Work")
        async with asyncio.timeout(_GUARD_SECONDS):
            await Signals.entered.wait()
        store.die()
    store.restart()


async def test_paused_time_is_not_part_of_the_turn_allowance(clock):
    store = CommitRecorder(documents=True)
    agent = Agent(
        model=_model(
            clock, (20, _call("work")), (20, _call("work")), (15, ModelChunk(text="done"))
        ),
        limits=Limits(timeout_seconds=_ALLOWANCE_SECONDS),
        plugins=[Work()],
    )
    spent: list[float] = []
    async with agent.session(id="case", store=store) as session:
        handle = await session.submit("Work twice")
        for _ in range(2):
            async with asyncio.timeout(_GUARD_SECONDS):
                await Signals.entered.wait()
            Signals.entered.clear()
            pausing = asyncio.create_task(session.pause())
            Signals.release.set()
            async with asyncio.timeout(_GUARD_SECONDS):
                await pausing
            Signals.release.clear()
            spent.append(store.checkpoints["case"]["turn"]["active_seconds"])
            await clock.advance(1_000)
            await session.resume()
        async with asyncio.timeout(_GUARD_SECONDS):
            result = await handle.result()
    assert result.completed and result.text == "done"
    assert 20 <= spent[0] < 30
    assert 40 <= spent[1] < 50


async def test_a_reopened_turn_continues_with_the_rest_of_its_allowance(clock):
    store = CrashingStore()
    await _crash_with_spent_time(store, clock)
    assert store.checkpoints["case"]["turn"]["active_seconds"] >= 50

    model = _model(clock, (20, ModelChunk(text="too late")), (20, ModelChunk(text="next")))
    # A changed timeout applies to new turns; the open turn keeps the one it started with.
    second = Agent(model=model, limits=Limits(timeout_seconds=600), plugins=[Hold()])
    async with second.session(id="case", store=store) as session:
        await _finish(session)
        ended = session.last(TurnEndedEvent)
        assert ended is not None and ended.reason is TurnOutcome.TIMEOUT
        async with asyncio.timeout(_GUARD_SECONDS):
            following = await session.run("Next")
    assert following.completed and following.text == "next"


async def test_an_exhausted_allowance_ends_the_turn_before_more_work(clock):
    store = CrashingStore()
    await _crash_with_spent_time(store, clock)
    # A commit can land after the allowance ran out, before the timeout was recorded.
    store.checkpoints["case"]["turn"]["active_seconds"] = 75.0
    model = _model(clock)
    second = Agent(model=model, limits=Limits(timeout_seconds=_ALLOWANCE_SECONDS), plugins=[Hold()])
    async with second.session(id="case", store=store) as session:
        await _finish(session)
        ended = session.last(TurnEndedEvent)
    assert ended is not None and ended.reason is TurnOutcome.TIMEOUT
    assert model.requests == []


async def test_each_turn_starts_with_the_full_allowance(clock):
    model = _model(clock, (50, ModelChunk(text="first")), (50, ModelChunk(text="second")))
    agent = Agent(model=model, limits=Limits(timeout_seconds=_ALLOWANCE_SECONDS))
    async with agent.session() as session:
        async with asyncio.timeout(_GUARD_SECONDS):
            first = await session.run("First")
        async with asyncio.timeout(_GUARD_SECONDS):
            second = await session.run("Second")
    assert [first.text, second.text] == ["first", "second"]
    assert first.completed and second.completed


async def test_a_turn_without_a_timeout_runs_as_long_as_it_needs(clock):
    model = _model(clock, (10_000, ModelChunk(text="done")))
    agent = Agent(model=model, limits=Limits(max_steps=5))
    async with agent.session() as session:
        async with asyncio.timeout(10_000 + _GUARD_SECONDS):
            result = await session.run("Take your time")
    assert result.completed and result.stop_reason is not StopReason.TIMEOUT
