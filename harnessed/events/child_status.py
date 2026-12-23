from dataclasses import field
from enum import StrEnum
from typing import Annotated

from pydantic import Field, PositiveInt
from pydantic.dataclasses import dataclass

from harnessed.models import VALUE_CONFIG, StopReason

from .turn import TurnOutcome


class ChildActivity(StrEnum):
    QUEUED = "queued"
    MODEL = "model"
    TOOL = "tool"
    WAITING_APPROVAL = "waiting_approval"
    IDLE = "idle"
    FINISHED = "finished"


class ChildReportState(StrEnum):
    PENDING = "pending"
    ANSWERED = "answered"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class ChildReport:
    request_id: Annotated[str, Field(min_length=1)]
    state: ChildReportState
    text: Annotated[str, Field(max_length=8192)] = ""


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class ChildRuntimeState:
    activity: ChildActivity = ChildActivity.QUEUED
    steps_completed: Annotated[int, Field(ge=0)] = 0
    step_limit: Annotated[int, Field(ge=0)] = 0
    token_budget: PositiveInt | None = field(default=None, kw_only=True)
    stop_reason: StopReason | TurnOutcome | None = field(default=None, kw_only=True)
    active_tools: tuple[str, ...] = ()
    last_progress: Annotated[str, Field(max_length=4096)] | None = None
    progress_at: float | None = None
    report: ChildReport | None = None
