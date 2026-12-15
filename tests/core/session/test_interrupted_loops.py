import asyncio

import pytest

from harnessed import ActiveTurn, Agent, Loop
from harnessed.models import ModelChunk
from harnessed.testing import CallbackModel
from tests._crashes import WAIT_SECONDS, CrashingStore, finish


class SingleStep(Loop):
    async def run_turn(self, turn: ActiveTurn) -> None:
        await turn.start()
        if not turn.ended and (turn.steps or await turn.step() is not None):
            await turn.end()


@pytest.mark.parametrize("loop", [None, SingleStep()])
async def test_an_interrupted_model_call_does_not_count_as_a_finished_step(loop):
    started, store, requests = asyncio.Event(), CrashingStore(), []

    async def respond(request):
        requests.append(request)
        if len(requests) == 1:
            started.set()
            await asyncio.Event().wait()
        yield ModelChunk(text="finished")

    opened = Agent(model=CallbackModel(respond), loop=loop)
    async with opened.session(id="s", store=store) as session:
        await session.submit("go")
        await asyncio.wait_for(started.wait(), WAIT_SECONDS)
        store.die()
    store.restart()
    async with opened.session(id="s", store=store) as session:
        await finish(session)
        assert [message.text for message in session.messages] == ["go", "finished"]


async def test_steered_input_is_answered_when_its_model_call_was_interrupted():
    first, second, proceed = asyncio.Event(), asyncio.Event(), asyncio.Event()
    store, requests = CrashingStore(), []

    async def respond(request):
        requests.append(request)
        if len(requests) == 1:
            first.set()
            await proceed.wait()
            yield ModelChunk(text="one")
            return
        if len(requests) == 2:
            second.set()
            await asyncio.Event().wait()
        yield ModelChunk(text="two")

    opened = Agent(model=CallbackModel(respond))
    async with opened.session(id="s", store=store) as session:
        await session.submit("go")
        await asyncio.wait_for(first.wait(), WAIT_SECONDS)
        await session.steer("also this")
        proceed.set()
        await asyncio.wait_for(second.wait(), WAIT_SECONDS)
        store.die()
    store.restart()
    async with opened.session(id="s", store=store) as session:
        await finish(session)
        assert [m.text for m in session.messages] == ["go", "one", "also this", "two"]
