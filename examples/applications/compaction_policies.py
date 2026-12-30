"""Run with: uv run python -m examples.applications.compaction_policies"""

import asyncio
from collections.abc import Callable

from harnessed import Agent, Compaction, Context
from harnessed.context import ContextState, at_ratio, every_turns
from harnessed.errors import ContextBudgetExceeded
from harnessed.events import CompactionAppliedEvent
from harnessed.models import GenerationSettings
from harnessed.sessions import SessionState
from harnessed.testing import ScriptedModel

_DETAILS = "detail " * 240


async def main() -> None:
    await compare("threshold", at_ratio(0.6))
    await compare("window", every_turns(1))
    await compare("periodic", every_turns(3))

    # Manual compaction is a core operation and uses the session model by default.
    model = ScriptedModel(["first", "second", "third", "Earlier work summarized."])
    async with Agent(model=model).session() as session:
        for index in range(3):
            await session.run(f"task {index}: " + _DETAILS)
        await session.pause()
        applied = await session.compact()
        assert applied is not None and session.status == "paused"
        print(f"Manual: {applied.before_tokens} -> {applied.after_tokens} tokens, still paused.")
        await session.resume()

    # The current task and tool schemas are never silently removed to fit a budget.
    model = ScriptedModel([])
    async with Agent(
        model=model, context=Context(max_tokens=100, compaction=Compaction())
    ).session() as session:
        try:
            await session.run("Current task that cannot be summarized away: " + "x" * 1000)
        except ContextBudgetExceeded as error:
            print(f"Guard stopped the request before calling the provider: {error}")
        assert model.requests == []


async def compare(name: str, trigger: Callable[[ContextState], bool]) -> None:
    answers = [f"answer {index}" for index in range(6)]
    model = ScriptedModel(answers, settings=GenerationSettings(max_tokens=256))
    summaries = ScriptedModel(["Preserve the public API and finish the open work."] * 6)
    app = Agent(
        model=model,
        instructions="Keep the goal and recent work accurate.",
        context=Context(
            max_tokens=2500,
            compaction=Compaction(
                trigger=trigger,
                model=summaries,
                keep_last_steps=1,
                max_summary_tokens=48,
            ),
        ),
    )
    async with app.session() as session:
        await session.run("GOAL: keep the public API stable. " + _DETAILS)
        applied: list[CompactionAppliedEvent] = []
        for index in range(1, 6):
            async with session.stream(f"task {index}: " + _DETAILS) as run:
                async for event in run:
                    if isinstance(event, CompactionAppliedEvent):
                        applied.append(event)
        print(f"{name}: {len(applied)} compactions")
        for compaction in applied:
            print(
                f"  {compaction.before_tokens} -> {compaction.after_tokens} "
                f"estimated input tokens; freed {compaction.freed_tokens} tokens"
            )
        assert applied and applied[-1].after_tokens < applied[-1].before_tokens
        assert SessionState.from_json(session.state().to_json()) == session.state()
        print("  Recent steps retained; compacted state round trip verified.")


if __name__ == "__main__":
    asyncio.run(main())
