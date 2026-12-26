"""Run with: uv run python -m examples.applications.29_agent_tool"""

import asyncio

from pydantic import BaseModel

from harnessed import Agent
from harnessed.models import ModelChunk, ToolCall
from harnessed.plugins import AgentTool
from harnessed.testing import ScriptedModel


class Review(BaseModel):
    approved: bool
    finding: str


async def main() -> None:
    answer = ToolCall("final_answer", {"approved": False, "finding": "Missing empty-list check."})
    reviewer = Agent(
        model=ScriptedModel([[ModelChunk(tool_call=answer)]]),
        instructions="Review the supplied code for edge cases.",
    )
    request = ToolCall("review_code", {"task": "Check def first(items): return items[0]"})
    agent = Agent(
        model=ScriptedModel([[ModelChunk(tool_call=request)], "Handle empty lists first."]),
        plugins=[
            AgentTool(reviewer, name="review_code", description="Review a function.", output=Review)
        ],
    )
    result = await agent.run("Review the first function.")
    for call, response in result.tool_calls:
        print(call.name, response.status, response.text)
    print(result.text)


if __name__ == "__main__":
    asyncio.run(main())
