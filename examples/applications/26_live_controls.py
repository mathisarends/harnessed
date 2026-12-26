"""Run with uv run --extra openai-live python -m examples.applications.26_live_controls"""

import asyncio

from examples.applications._simulated_openai import SimulatedOpenAI
from harnessed import Agent
from harnessed.integrations.openai_live import LiveCommandError, LiveControl, LiveEvent, VoiceAgent
from harnessed.testing import ScriptedModel

_CONFIRM_SECONDS = 3.0
_DEADLINE_SECONDS = 15.0


async def change_address(live: LiveControl, *, formal: bool) -> None:
    instruction = "Use formal address from now on." if formal else "Use informal address."
    receipt = await live.instructions.append(instruction)
    try:
        accepted = await receipt.wait(timeout_seconds=_CONFIRM_SECONDS)
    except LiveCommandError as error:
        print("Preference rejected", error.event.error.code)
    except TimeoutError:
        print("Preference unconfirmed", receipt.event_id)
    else:
        print("Preference accepted", accepted.client_event_id)


def observe(event: LiveEvent) -> None:
    print("Live event", event.type)


async def simulate_provider(openai: SimulatedOpenAI) -> None:
    instruction = await openai.commands.get()
    print("Profile change", instruction["content"])
    await openai.send(
        "session.instructions.appended",
        client_event_id=instruction["event_id"],
        start_ms=100,
        end_ms=100,
    )
    for _ in range(2):
        command = await openai.commands.get()
        print(command["type"], command["content"])
    await openai.send("session.usage.updated", usage={"seconds": 12})


async def main() -> None:
    async with asyncio.timeout(_DEADLINE_SECONDS), SimulatedOpenAI.start() as (openai, client):
        voice = VoiceAgent(Agent(model=ScriptedModel([])), client=client)
        async with (
            voice.attach("live_existing", on_event=observe) as stream,
            asyncio.TaskGroup() as simulation,
        ):
            simulation.create_task(simulate_provider(openai))
            await change_address(stream.live, formal=True)
            await stream.live.thinking.append("The next appointment starts at 14:00.")
            await stream.live.commentary.append("Your appointment starts in five minutes.")
        result = await stream.result()
        print("Existing call", result.reason)


if __name__ == "__main__":
    asyncio.run(main())
