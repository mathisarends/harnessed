"""Run with: uv run python -m examples.plugin_authoring.plugin_lifecycle"""

import asyncio
from dataclasses import dataclass
from typing import Protocol, override

from harnessed import Agent, Approvals, Plugin, PluginScope, PluginState, needs, tool
from harnessed.events import TurnEndedEvent
from harnessed.hooks import ExecuteTool, Next
from harnessed.models import Decision, ModelChunk, ToolCall, ToolResult
from harnessed.testing import ScriptedModel


class Notes(Protocol):
    @property
    def entries(self) -> list[str]: ...

    async def save(self, text: str) -> str: ...


class MemoryNotes:
    def __init__(self) -> None:
        self.entries: list[str] = []

    async def save(self, text: str) -> str:
        self.entries.append(text)
        return f"Saved note {len(self.entries)}"


class NotesBackend(Plugin):
    @override
    async def setup(self, scope: PluginScope) -> None:
        scope.provide(Notes, MemoryNotes())


@dataclass(frozen=True, slots=True)
class NotesConfig:
    instruction: str = "Use save_note to save notes."


class NotesTools(Plugin):
    notes = needs(Notes)

    saved = PluginState[int](int)

    def __init__(self, config: NotesConfig) -> None:
        super().__init__()
        self._instruction = config.instruction

    @override
    def instructions(self) -> str:
        return self._instruction

    @tool(description="Save a note.")
    async def save_note(self, text: str) -> str:
        result = await self.notes.save(text)
        self.saved += 1
        return result

    @override
    async def teardown(self, scope: PluginScope) -> None:
        print(f"Notes plugin stopped after {self.saved} saves in this mount.")


class Trace(Plugin):
    @override
    async def setup(self, scope: PluginScope) -> None:
        @scope.on(ExecuteTool)
        async def around_tool(event: ExecuteTool, next_: Next[ToolResult]) -> ToolResult:
            print(f"before {event.call.name}")
            result = await next_()
            print(f"after {event.call.name}: {result.status}")
            return result

        # Recorded events are hooks themselves; no wrapper event is needed.
        @scope.on(TurnEndedEvent)
        def record(event: TurnEndedEvent) -> None:
            print(f"turn {event.turn_id} ended: {event.reason}")


async def main() -> None:
    notes = NotesTools(NotesConfig())
    agent = Agent(
        model=ScriptedModel(
            [
                [ModelChunk(tool_call=ToolCall("save_note", {"text": "Try Harnessed"}))],
                "The note has been saved.",
            ]
        ),
        approvals=Approvals(default=Decision.ASK, approver=lambda _: Decision.ALLOW),
        plugins=[notes, NotesBackend(), Trace()],
    )

    async with agent.session() as session:
        print((await session.run("Save a note.")).text)
        print(session.scope[Notes].entries)


if __name__ == "__main__":
    asyncio.run(main())
