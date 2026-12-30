from enum import StrEnum

from harnessed import Inject, Plugin, ToolContext, event, tool
from harnessed.events import RecordedEvent, TransientEvent


class TrainingEventKind(StrEnum):
    PROGRESS = "training.progress"
    EPOCH_COMPLETED = "training.epoch.completed"


@event(TrainingEventKind.PROGRESS)
class ProgressEvent(TransientEvent):
    percent: float


@event(TrainingEventKind.EPOCH_COMPLETED)
class EpochCompletedEvent(RecordedEvent):
    epoch: int


class Training(Plugin):
    emits = (ProgressEvent, EpochCompletedEvent)

    @tool(readonly=True, description="Simulate one epoch of training.")
    async def train(self, *, ctx: Inject[ToolContext]) -> str:
        await ctx.emit(ProgressEvent(percent=50.0))
        await ctx.emit(EpochCompletedEvent(epoch=1))
        return "Done"
