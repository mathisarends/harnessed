"""Run with: uv run python -m examples.applications.02_ui_stream"""

import asyncio

from pydantic import BaseModel

from harnessed import Agent, Inject, Plugin, ToolContext, tool
from harnessed.events import Approval, Reasoning, Session, Text, Tool
from harnessed.events.stream import TurnResultEvent
from harnessed.models import ModelChunk, ToolCall, ToolCallDelta, ToolCallStart
from harnessed.testing import ScriptedModel


class Notes(Plugin):
    @tool(description="Publish a note; this offline example only simulates the effect.")
    async def publish(self, text: str, *, call: Inject[ToolContext]) -> str:
        await call.progress("Preparing note")
        return f"Published: {text}"


class Report(BaseModel):
    summary: str


async def main():
    model = ScriptedModel(
        [
            [
                ModelChunk(reasoning="A note needs permission."),
                ModelChunk(tool_call_start=ToolCallStart(0, "publish", "note")),
                ModelChunk(tool_call_delta=ToolCallDelta(0, '{"text":', "publish", "note")),
                ModelChunk(
                    tool_call_delta=ToolCallDelta(0, '"Review completed"}', "publish", "note")
                ),
                ModelChunk(tool_call=ToolCall("publish", {"text": "Review completed"}, "note")),
            ],
            [
                ModelChunk(text="The note is ready."),
                ModelChunk(
                    tool_call=ToolCall("final_answer", {"summary": "Published the review note."})
                ),
            ],
        ]
    )
    agent = Agent(model=model, plugins=[Notes()])
    async with (
        agent.session() as session,
        session.stream("Publish the review note.", output=Report) as stream,
    ):
        async for event in stream:
            match event:
                case Text.DeltaEvent(text=text):
                    print(text)
                case Reasoning.DeltaEvent(text=text):
                    print("Thinking:", text)
                case Tool.CallGenerationStartedEvent(call=preview):
                    print("Generating call:", preview.name)
                case Tool.ArgumentsDeltaEvent(delta=delta):
                    print("Arguments:", delta.arguments)
                case Tool.CallRequestedEvent(call=call):
                    print("Requested:", call.name)
                case Tool.ProgressEvent(text=text):
                    print("Progress:", text)
                case Tool.CallFinishedEvent(call=call, result=result):
                    print(call.name, result.status)
                case Approval.NeededEvent(request_id=request_id, call=call):
                    # A UI would present this choice; the demo explicitly approves.
                    print("Approving:", call.name)
                    await session.approvals.allow(request_id)
                case TurnResultEvent(result=result):
                    print("Report:", result.output.summary)
                    print("Stop reason:", result.stop_reason)
                case Session.StatusChangedEvent(status=status):
                    print("Session:", status)


if __name__ == "__main__":
    asyncio.run(main())
