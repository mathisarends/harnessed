"""Run with: uv run python -m examples.plugin_authoring.12_custom_events"""

import asyncio
from typing import Annotated

from pydantic import Field, TypeAdapter

from examples.plugin_authoring.training import Training
from examples.plugin_authoring.training.events import EpochCompletedEvent, ProgressEvent
from harnessed import Agent
from harnessed.events import TextDeltaEvent
from harnessed.events.stream import StreamEvent
from harnessed.testing import ScriptedModel, call

type TrainingEvent = Annotated[
    StreamEvent[str] | ProgressEvent | EpochCompletedEvent,
    Field(discriminator="type"),
]


async def main() -> None:
    adapter = TypeAdapter(TrainingEvent)
    print("Application discriminator:", adapter.json_schema()["discriminator"]["propertyName"])
    agent = Agent(
        model=ScriptedModel([call(Training.train), "Training is complete."]),
        plugins=[Training()],
    )
    audit: list[EpochCompletedEvent] = []
    async with agent.session() as session, session.stream("Train the model") as run:
        async for event in run:
            match event:
                case ProgressEvent(percent=percent):
                    print(f"Training {percent}%")
                case EpochCompletedEvent(epoch=epoch):
                    audit.append(event)
                    print("Completed epoch", epoch)
                case TextDeltaEvent(text=text):
                    print(text)
    payload = adapter.dump_json(audit[0])
    decoded = adapter.validate_json(payload)
    assert isinstance(decoded, EpochCompletedEvent)
    print("Recorded epoch", decoded.epoch)


if __name__ == "__main__":
    asyncio.run(main())
