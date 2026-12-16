from enum import StrEnum

from harnessed import event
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
