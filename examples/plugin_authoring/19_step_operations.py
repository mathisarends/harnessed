"""Run with: uv run python -m examples.plugin_authoring.19_step_operations

A loop composes a step from the turn's operations instead of calling ``turn.step()``.
``RuleLoop`` answers a step from a rule table and runs the tool call through the
usual policy and records, without a model. When no rule fits it leaves the step
open, and ``HandOver`` lets the built-in loop answer it.
"""

import asyncio
from typing import override

from harnessed import ActiveTurn, Harness, Loop, Plugin, ReActLoop, StepSettings, tool
from harnessed.events import ModelRequestedEvent
from harnessed.models import AssistantMessage, ModelInfo, ToolCall
from harnessed.testing import ScriptedModel

ROOMS = ("hall", "kitchen", "attic")
RULES = ModelInfo("room-rules")


class Lights(Plugin):
    @tool
    def turn_on(self, room: str) -> str:
        """Turn on the light of a room."""
        return f"The {room} light is on."


class RuleLoop(Loop):
    """Answer a step with the tool call a rule names; leave it open otherwise."""

    @override
    async def run_turn(self, turn: ActiveTurn) -> None:
        await turn.start()
        request = await turn.open_step()
        if request is None:
            return
        asked = request.messages[-1].text.lower()
        room = next((name for name in ROOMS if name in asked), None)
        if room is None or "turn on" not in asked:
            return
        reply = AssistantMessage(tool_calls=(ToolCall("turn_on", {"room": room}),))
        await turn.record(request, reply, model=RULES)
        (result,) = await turn.call_tools(reply.tool_calls)
        print(f"  rule ran turn_on({room!r}): {result.text}")
        await turn.close_step()
        await turn.end()


class HandOver(Loop):
    """Let ``backup`` continue the turn that ``first`` left open."""

    def __init__(self, first: Loop, backup: Loop) -> None:
        super().__init__()
        self.first = first
        self.backup = backup

    @property
    @override
    def step_settings(self) -> StepSettings:
        return self.backup.step_settings

    @override
    async def run_turn(self, turn: ActiveTurn) -> None:
        await self.first.run_turn(turn)
        if not turn.ended:
            await self.backup.run_turn(turn)


async def main() -> None:
    # A session whose loop answers every step itself lists no model.
    async with Harness(RuleLoop(), Lights()).session() as session:
        print("Rules only:")
        await session.run("Please turn on the attic light.")
        recorded = session.last(ModelRequestedEvent)
        assert recorded is not None
        print(f"  step recorded as answered by: {recorded.model.name}")

    model = ScriptedModel(["One light is on: the hall."])
    loop = HandOver(RuleLoop(), ReActLoop())
    async with Harness(model, loop, Lights()).session() as session:
        print("Rules, then the model:")
        await session.run("Turn on the hall light.")
        result = await session.run("How many lights are on?")
        print(f"  model answered: {result.text}")
        print(f"  requests sent to the model: {len(model.requests)}")


if __name__ == "__main__":
    asyncio.run(main())
