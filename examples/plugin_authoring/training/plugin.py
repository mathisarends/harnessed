from harnessed import Inject, Plugin, ToolContext, tool

from .events import EpochCompletedEvent, ProgressEvent


class Training(Plugin):
    emits = (ProgressEvent, EpochCompletedEvent)

    @tool(readonly=True, description="Simulate one epoch of training.")
    async def train(self, *, ctx: Inject[ToolContext]) -> str:
        await ctx.emit(ProgressEvent(percent=50.0))
        await ctx.emit(EpochCompletedEvent(epoch=1))
        return "Done"
