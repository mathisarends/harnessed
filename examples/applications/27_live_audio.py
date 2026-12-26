"""Run with uv run --extra openai-live python -m examples.applications.27_live_audio"""

import asyncio

from examples.applications._simulated_openai import SimulatedOpenAI
from harnessed import Agent
from harnessed.integrations.openai_live import VoiceAgent
from harnessed.testing import ScriptedModel

_DEADLINE_SECONDS = 15.0
_SAMPLES_PER_CHUNK = 480


async def simulate_provider(openai: SimulatedOpenAI) -> None:
    await openai.commands.get()
    microphone = await openai.commands.get()
    await openai.send("session.output_audio.delta", delta=microphone["audio"])
    for kind in ("session.input_audio.muted", "session.input_audio.unmuted"):
        command = await openai.commands.get()
        await openai.send(kind, client_event_id=command["event_id"])


async def main() -> None:
    playback: asyncio.Queue[bytes] = asyncio.Queue()
    microphone = b"\x00\x00" * _SAMPLES_PER_CHUNK
    async with asyncio.timeout(_DEADLINE_SECONDS), SimulatedOpenAI.start() as (openai, client):
        voice = VoiceAgent(Agent(model=ScriptedModel([])), client=client)
        async with (
            voice.websocket(
                audio_format={"type": "audio/pcm", "rate": 24000},
                on_audio=playback.put_nowait,
            ) as stream,
            asyncio.TaskGroup() as simulation,
        ):
            simulation.create_task(simulate_provider(openai))
            print("Ready", stream.started.session.id)
            await stream.live.input_audio.append(microphone)
            chunk = await playback.get()
            print("Received", len(chunk), "PCM16 bytes")
            muted = await stream.live.input_audio.mute()
            await muted.wait(timeout_seconds=_DEADLINE_SECONDS)
            unmuted = await stream.live.input_audio.unmute()
            await unmuted.wait(timeout_seconds=_DEADLINE_SECONDS)
            closed = await stream.live.close()
            print("Closed", closed.reason, closed.usage.seconds)


if __name__ == "__main__":
    asyncio.run(main())
