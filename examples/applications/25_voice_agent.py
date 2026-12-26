"""Run with: uv run --extra openai-live python -m examples.applications.25_voice_agent"""

import asyncio

from examples.applications._simulated_openai import SimulatedOpenAI
from harnessed import Agent, ApprovalRules, Approvals, Inject, Plugin, ToolContext, tool
from harnessed.events import ApprovalNeededEvent, ToolCallFinishedEvent, ToolProgressEvent
from harnessed.integrations.openai_live import SpeechEvent, VoiceAgent
from harnessed.testing import ScriptedModel, call


class Calendar(Plugin):
    @tool(description="Book an appointment for a day.")
    async def book(self, day: str, *, context: Inject[ToolContext]) -> str:
        await context.progress("Checking the appointment slot.")
        return f"Booked {day}, 14:00."


async def talk(openai: SimulatedOpenAI) -> None:
    await openai.voice("Hello, how can I help?")
    await openai.user("Please book Thursday.")
    await openai.delegate()
    print("Spoken by the voice:", await openai.spoken())
    print("Spoken by the voice:", await openai.spoken())
    await openai.voice("Thursday at two is booked.")
    await openai.user("Thanks, bye.")
    await openai.end()


async def main() -> None:
    agent = Agent(
        model=ScriptedModel(
            [call(Calendar.book, day="Thursday"), "You are booked for Thursday at 14:00."]
        ),
        approvals=Approvals(rules=ApprovalRules(ask=[Calendar.book])),
        plugins=[Calendar()],
    )
    # For a real conversation, omit client= and pass the browser's WebRTC offer.
    async with SimulatedOpenAI.start() as (openai, client), asyncio.TaskGroup() as people:
        voice = VoiceAgent(agent, instructions="You are Nova, friendly and brief.", client=client)
        async with voice.stream("offer from the browser") as stream:
            print("Send to the browser:", stream.sdp_answer)
            people.create_task(talk(openai))
            async for event in stream:
                match event:
                    case SpeechEvent(speaker=speaker, text=text):
                        print(f"{speaker}: {text}")
                    case ApprovalNeededEvent(request_id=request_id, call=tool_call):
                        print("Simulated approval in the app:", tool_call.name)
                        await stream.session.approvals.allow(request_id)
                    case ToolProgressEvent(text=text):
                        print("Silent progress:", text)
                    case ToolCallFinishedEvent(result=result):
                        print("Tool:", result.text)
        result = await stream.result()
        print(f"Ended by {result.reason} after {result.duration_seconds:.1f} seconds")


if __name__ == "__main__":
    asyncio.run(main())
