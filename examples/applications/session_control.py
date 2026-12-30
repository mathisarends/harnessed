"""Run with: uv run python -m examples.applications.session_control"""

import asyncio

from harnessed import Agent, Plugin, SessionStatus, tool
from harnessed.events import TurnOutcome
from harnessed.models import UserMessage
from harnessed.testing import ScriptedModel, call

_DEADLINE_SECONDS = 3.0
_WORK_SECONDS = 0.02


class Work(Plugin, provides=True):
    def __init__(self) -> None:
        super().__init__()
        self.started = asyncio.Event()
        self.finished = []

    @tool(
        readonly=True,
        description="Process one work item; observe cancellation of an async operation.",
    )
    async def process(self, item: str) -> str:
        self.started.set()
        await asyncio.sleep(_WORK_SECONDS)  # Simulated async work finishes independently of the UI.
        self.finished.append(item)
        return f"Processed {item}"


async def main() -> None:
    await pause_and_resume()
    await end_a_turn(immediate=False)
    await end_a_turn(immediate=True)


async def pause_and_resume() -> None:
    work = Work()
    model = ScriptedModel([call("process", item="a"), "First complete.", "Second complete."])
    async with Agent(model=model, plugins=[work]).session() as session:
        active = session.scope[Work]
        first = await session.submit("Process a.")
        await asyncio.wait_for(active.started.wait(), _DEADLINE_SECONDS)
        second = await session.submit("Then summarize.")
        await session.pause()  # Wait for the current step to commit.
        assert session.status is SessionStatus.PAUSED and not first.done()
        print("Paused after committing tool results:", active.finished)
        # Quiet, durable context.
        await session.append_message(UserMessage("The latest checks passed."))
        await session.resume()
        print((await first.result()).text, (await second.result()).text)
        await session.wait_until_idle()


async def end_a_turn(*, immediate: bool) -> None:
    work = Work()
    model = ScriptedModel([call("process", item="a"), "Fresh work complete."])
    async with Agent(model=model, plugins=[work]).session() as session:
        active = session.scope[Work]
        running = await session.submit("Start work.")
        await asyncio.wait_for(active.started.wait(), _DEADLINE_SECONDS)
        queued = await session.submit("Queued work.")
        await asyncio.sleep(0)
        if immediate:
            await session.abort()  # Cancel the tool now and repair its outstanding call.
        else:
            await session.stop()  # Complete the current step.
        result = await running.result()
        assert result.outcome is (TurnOutcome.ABORTED if immediate else TurnOutcome.STOPPED)
        assert (await queued.result()).outcome is TurnOutcome.DISCARDED
        assert session.status is SessionStatus.IDLE
        print("Turn ended:", result.outcome, "; completed work:", active.finished)
        print((await session.run("Start a fresh task.")).text)


if __name__ == "__main__":
    asyncio.run(main())
