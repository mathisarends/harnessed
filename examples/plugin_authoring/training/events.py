from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

from harnessed.events import DurableEvent, TransientEvent


class TrainingEventKind(StrEnum):
    PROGRESS = "training.progress"
    EPOCH_COMPLETED = "training.epoch.completed"


@dataclass(frozen=True, slots=True)
class ProgressEvent(TransientEvent):
    percent: float
    type: Literal[TrainingEventKind.PROGRESS] = field(
        default=TrainingEventKind.PROGRESS, kw_only=True
    )


@dataclass(frozen=True, slots=True)
class EpochCompletedEvent(DurableEvent):
    epoch: int
    type: Literal[TrainingEventKind.EPOCH_COMPLETED] = field(
        default=TrainingEventKind.EPOCH_COMPLETED, kw_only=True
    )
