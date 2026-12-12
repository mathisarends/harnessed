from harnessed import Inject, Plugin, ToolContext, tool

from . import events

class Training(Plugin):
    # Static checkers cannot infer class members from the emits tuple.
    ProgressEvent = events.ProgressEvent
    EpochCompletedEvent = events.EpochCompletedEvent

    @tool(readonly=True)
    async def train(self, *, ctx: Inject[ToolContext]) -> str: ...
