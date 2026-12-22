"""Run with: uv run python -m examples.getting_started.04_structured_output"""

import asyncio
from typing import Literal

from pydantic import BaseModel

from harnessed import Agent, ReActLoop
from harnessed.models import ModelChunk, ToolCall
from harnessed.testing import ScriptedModel


class Triage(BaseModel):
    severity: Literal["low", "high", "critical"]
    owner: str
    summary: str


async def main() -> None:
    model = ScriptedModel(
        [
            [ModelChunk(tool_call=ToolCall("final_answer", {"severity": "unknown"}))],
            [
                ModelChunk(
                    tool_call=ToolCall(
                        "final_answer",
                        {
                            "severity": "high",
                            "owner": "auth",
                            "summary": "Expired sessions stay signed in.",
                        },
                    )
                )
            ],
        ]
    )
    agent = Agent(model=model, loop=ReActLoop(output_retries=1))
    async with agent.session() as session:
        result = await session.run("Triage the stale-login bug.", output=Triage)
        report = result.require_output()
        print(report.severity, report.owner)
        print(report.summary)
        print("Model requests:", len(model.requests))
        print("Application tool calls:", len(result.tool_calls))


if __name__ == "__main__":
    asyncio.run(main())
