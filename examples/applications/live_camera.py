"""Run with uv run --extra openai-live python -m examples.applications.live_camera"""

import asyncio

from harnessed import Agent
from harnessed.models import ImagePart, UserMessage
from harnessed.openai_live import DelegationVideoDeltaEvent, LiveEvent, VoiceAgent
from harnessed.testing import ScriptedModel

from .simulated_openai import SimulatedOpenAI

_DEADLINE_SECONDS = 15.0
_PIXEL = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def observe(event: LiveEvent) -> None:
    if isinstance(event, DelegationVideoDeltaEvent):
        print("Frame", event.frame_index, "chunk", event.chunk_index, "of", event.chunk_count)


async def main() -> None:
    model = ScriptedModel(["I see one pixel.", "The camera also shows one pixel."])
    async with asyncio.timeout(_DEADLINE_SECONDS), SimulatedOpenAI.start() as (openai, client):
        voice = VoiceAgent(Agent(model=model), client=client)
        async with voice.stream("browser offer", on_event=observe) as stream:
            # The application can share a selected snapshot with the next agent step.
            snapshot = ImagePart(f"data:image/png;base64,{_PIXEL}")
            stream.session.observe(UserMessage((snapshot,)), source="camera")
            await openai.user("What is in my snapshot?")
            await openai.delegate()
            answer = await openai.spoken()
            print("Selected snapshot", answer)

            # Simulate the optional sideband events for a camera-only delegation.
            delegation_id = await openai.delegate(video_frame_count=1)
            await openai.video(delegation_id, _PIXEL[:40], chunk_count=2)
            await openai.video(delegation_id, _PIXEL[40:], chunk_index=1, chunk_count=2)
            answer = await openai.spoken()
            print("Delegated frame", answer)


if __name__ == "__main__":
    asyncio.run(main())
