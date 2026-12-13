"""Ask a spoken question by text and save the reply as a mono PCM16 WAV file.

Run with uv run --extra realtime python -m examples.applications.25_realtime --help.
"""

import argparse
import asyncio
import wave
from collections.abc import AsyncIterator
from pathlib import Path

from pydantic_ai.realtime.openai_live import OpenAILiveModelSettings

from harnessed import Agent, Plugin, tool
from harnessed.integrations.realtime import RealtimeLoop
from harnessed.models.pydantic_ai import PydanticAIRealtime

_LIVE = "openai:gpt-live-1"
_TIMEOUT_SECONDS = 90


class Venue(Plugin):
    @tool(readonly=True)
    def room(self) -> str:
        """Find the room for today's workshop."""
        return "Room 12, second floor"


async def save_speech(chunks: AsyncIterator[bytes], output: wave.Wave_write) -> None:
    async for chunk in chunks:
        output.writeframesraw(chunk)


async def ask(loop: RealtimeLoop, question: str, destination: Path) -> None:
    agent = Agent(loop=loop, instructions="Use the room tool. Reply briefly.", plugins=[Venue()])
    with destination.open("xb") as file, wave.open(file, "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        # Close the session to end the audio iterator before joining the writer.
        async with (
            asyncio.timeout(_TIMEOUT_SECONDS),
            asyncio.TaskGroup() as tasks,
            agent.session() as session,
        ):
            live = session.plugin(RealtimeLoop)
            output.setframerate(live.output_sample_rate)
            tasks.create_task(save_speech(live.audio(), output))
            result = await session.run(question)
            print(result.text)


def main() -> None:
    parser = argparse.ArgumentParser(description="Ask a realtime model and save its spoken reply.")
    parser.add_argument(
        "model", choices=["openai:gpt-realtime-2.1", "google:gemini-3.8-live", _LIVE]
    )
    parser.add_argument("destination", type=Path, help="New .wav file")
    parser.add_argument("--question", default="Where is today's workshop?")
    parser.add_argument(
        "--idle-audio", action="store_true", help="Send billable silence to drive GPT Live"
    )
    args = parser.parse_args()
    if args.model == _LIVE:
        if not args.idle_audio:
            parser.error("Without a microphone GPT Live requires --idle-audio (billable).")
        settings = OpenAILiveModelSettings(openai_live_idle_audio=True)
        loop = RealtimeLoop(PydanticAIRealtime(_LIVE, settings=settings))
    else:
        loop = RealtimeLoop(args.model)
    asyncio.run(ask(loop, args.question, args.destination))


if __name__ == "__main__":
    main()
