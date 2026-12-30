"""Run with: uv run python -m examples.applications.context_strategies (offline)."""

import asyncio

from harnessed import Agent, Compaction, Context, Plugin, hook, tool
from harnessed.context import at_ratio
from harnessed.events import CompactionAppliedEvent, SpillCreatedEvent
from harnessed.hooks import Next, PreStep, StepDecision
from harnessed.models import ModelChunk, UserMessage
from harnessed.plugins import LatestObservationOnly, ToolOutputPreview
from harnessed.testing import ScriptedModel, call


class WorkspaceState(Plugin):
    def __init__(self) -> None:
        super().__init__()
        self.frame = 0

    @hook(PreStep)
    async def observe(self, event: PreStep, next_: Next[StepDecision]) -> StepDecision:
        self.frame += 1
        event.session.observe(
            UserMessage(f"FULL current workspace frame {self.frame}"), source="workspace"
        )
        return await next_()


class Reports(Plugin):
    @tool(readonly=True, description="Read the simulated large report.")
    async def read_report(self, path: str) -> str:
        return f"Report: {path}\n" + "A long result with useful details.\n" * 1000


async def main() -> None:
    model = ScriptedModel(
        [
            "Initial context accepted.",
            call("read_report", path="report.txt"),
            [ModelChunk(text="The report is stored for ranged reads.")],
        ]
    )
    preview = ToolOutputPreview(threshold_tokens=100, preview_tokens=8)
    agent = Agent(
        model=model,
        plugins=[Reports(), WorkspaceState(), LatestObservationOnly(), preview],
        context=Context(
            max_tokens=2000,
            compaction=Compaction(
                trigger=at_ratio(0.3),
                model=ScriptedModel(["The initial task was completed."]),
                keep_last_steps=1,
                max_summary_tokens=32,
            ),
        ),
    )
    async with agent.session() as session:
        await session.run("Old task context: " + "x" * 2000)
        result = await session.run("Inspect the report.")
        print(result.text)
        for event in result.events:
            match event:
                case CompactionAppliedEvent(through=through, summary=summary):
                    print(f"Compacted event prefix [0, {through}): {summary[:100]}")
                case SpillCreatedEvent(tokens=tokens, ref=ref):
                    print(f"Spilled {tokens} estimated tokens to {ref.path}")
        print("Current observation:", model.requests[-1].messages[-1].text)


if __name__ == "__main__":
    asyncio.run(main())
