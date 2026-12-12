from enum import StrEnum

from harnessed import event
from harnessed.events import DurableEvent, TransientEvent


class TrainingEventKind(StrEnum):
    PROGRESS = "training.progress"
    EPOCH_COMPLETED = "training.epoch.completed"


@event(TrainingEventKind.PROGRESS)
class ProgressEvent(TransientEvent):
    percent: float


@event(TrainingEventKind.EPOCH_COMPLETED)
class EpochCompletedEvent(DurableEvent):
    epoch: int
