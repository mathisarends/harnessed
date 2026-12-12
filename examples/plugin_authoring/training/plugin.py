from harnessed import Inject, Plugin, ToolContext, tool

from .events import EpochCompletedEvent, ProgressEvent


class Training(Plugin):
    emits = (ProgressEvent, EpochCompletedEvent)

    @tool(readonly=True)
    async def train(self, *, ctx: Inject[ToolContext]) -> str:
        """Simulate one epoch of training."""
        await ctx.emit(ProgressEvent(percent=50.0))
        await ctx.emit(EpochCompletedEvent(epoch=1))
        return "Done"
