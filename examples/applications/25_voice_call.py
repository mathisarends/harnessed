"""Run with: uv run --extra openai-live python -m examples.applications.25_voice_call"""

import asyncio

from examples.applications._simulated_openai import SimulatedOpenAI
from harnessed import Agent, ApprovalRules, Approvals, Plugin, tool
from harnessed.events import ApprovalNeededEvent, ToolCallFinishedEvent
from harnessed.integrations.openai_live import SpeechEvent, VoiceAgent
from harnessed.testing import ScriptedModel, call


class Calendar(Plugin):
    @tool(description="Book an appointment for a day.")
    async def book(self, day: str) -> str:
        return f"Booked {day}, 14:00."


async def talk(openai: SimulatedOpenAI) -> None:
    await openai.voice("Hello, how can I help?")
    await openai.caller("Please book Thursday.")
    await openai.delegate()
    print("Spoken by the voice:", await openai.spoken())
    print("Spoken by the voice:", await openai.spoken())
    await openai.voice("Thursday at two is booked.")
    await openai.caller("Thanks, bye.")
    await openai.end()


async def main() -> None:
    agent = Agent(
        model=ScriptedModel(
            [call(Calendar.book, day="Thursday"), "You are booked for Thursday at 14:00."]
        ),
        approvals=Approvals(rules=ApprovalRules(ask=[Calendar.book])),
        plugins=[Calendar()],
    )
    # With a real call, omit client= and pass the browser's WebRTC offer.
    async with SimulatedOpenAI.start() as (openai, client), asyncio.TaskGroup() as people:
        voice = VoiceAgent(agent, instructions="You are Nova, friendly and brief.", client=client)
        async with voice.stream("offer from the browser") as phone:
            print("Send to the browser:", phone.answer)
            people.create_task(talk(openai))
            async for event in phone:
                match event:
                    case SpeechEvent(speaker=speaker, text=text):
                        print(f"{speaker}: {text}")
                    case ApprovalNeededEvent(request_id=request_id, call=tool_call):
                        print("Approved in the app:", tool_call.name)
                        await phone.session.approvals.allow(request_id)
                    case ToolCallFinishedEvent(result=result):
                        print("Tool:", result.text)
        result = await phone.result()
        print(f"Ended by {result.reason} after {result.duration_seconds:.1f} seconds")


if __name__ == "__main__":
    asyncio.run(main())
