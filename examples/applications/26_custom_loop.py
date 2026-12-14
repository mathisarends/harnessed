"""Try local actions, delegation and a normal model step without provider credentials.

Run with uv run python -m examples.applications.26_custom_loop, then add --deny.
"""

import argparse
import asyncio
import json
from collections.abc import AsyncIterator
from typing import ClassVar

from harnessed import ActiveTurn, Agent, Approvals, Loop, Plugin, hook, tool
from harnessed.hooks import Next, PrepareDelegation
from harnessed.models import Message, ModelChunk, ModelRequest, ToolCall, ToolMessage, ToolStatus
from harnessed.plugins import Subagents
from harnessed.testing import CallbackModel


class Venue(Plugin):
    @tool(readonly=True)
    def room(self) -> str:
        """Find the room for the workshop."""
        return "Room 12"

    @hook(PrepareDelegation)
    async def share_room(
        self, _event: PrepareDelegation, next_: Next[tuple[Message, ...]]
    ) -> tuple[Message, ...]:
        # Share only the local call and reviewed result with the directions agent.
        messages = await next_()
        return messages[-2:]


class WorkshopLoop(Loop):
    requires_model: ClassVar[bool] = True

    async def run_turn(self, turn: ActiveTurn) -> None:
        await turn.start()
        if not turn.steps:
            await turn.call_tool(ToolCall("room"))
        if turn.ended:
            return
        room = turn.steps[0].action_result
        if len(turn.steps) == 1 and room is not None and room.status == ToolStatus.OK:
            await turn.delegate("guide", "Give directions to the room.", fork=True)
        if turn.ended:
            return
        # A pause can arrive between any two steps. Resume with the recorded result.
        if turn.steps[-1].action is not None and await turn.step() is None:
            return
        while not await turn.may_stop():
            if await turn.step() is None:
                return
        await turn.end()


async def directions(request: ModelRequest) -> AsyncIterator[ModelChunk]:
    room = next(m.text for m in request.messages if isinstance(m, ToolMessage))
    yield ModelChunk(text=f"{room} is on the second floor. Take the stairs on the left.")


async def answer(request: ModelRequest) -> AsyncIterator[ModelChunk]:
    last = request.messages[-1]
    if isinstance(last, ToolMessage) and not last.is_error:
        receipt = json.loads(last.text)
        yield ModelChunk(text=receipt["text"])
    elif isinstance(last, ToolMessage):
        yield ModelChunk(text="The guide was unavailable. Ask at reception.")
    else:
        yield ModelChunk(text="The regular loop is active.")


async def main(*, deny: bool) -> None:
    guide = Agent(model=CallbackModel(directions))
    agent = Agent(
        model=CallbackModel(answer),
        approvals=Approvals(deny=[Subagents.delegate] if deny else []),
        plugins=[Venue(), Subagents({"guide": guide})],
    )
    async with agent.session() as session:
        async with session.mount(WorkshopLoop()):
            result = await session.run("Where is my workshop? My booking number is 123.")
            for call, receipt in result.tool_calls:
                print(f"{call.name} -> {receipt.status}")
            print(result.text)
            print(f"Child sessions: {len(session.children)}")
        ordinary = await session.run("Which loop is active?")
        print(ordinary.text)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deny", action="store_true", help="Deny the call to the guide")
    asyncio.run(main(deny=parser.parse_args().deny))
