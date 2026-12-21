from dataclasses import field
from enum import StrEnum
from typing import Literal

from pydantic import PositiveInt
from pydantic.dataclasses import dataclass

from harnessed.events import RecordedEvent
from harnessed.events.base import Identifier
from harnessed.models import VALUE_CONFIG


class RuleEventKind(StrEnum):
    TRIGGERED = "rule.triggered"


class RuleAction(StrEnum):
    NOTE = "note"
    CONTEXT = "context"
    STEER = "steer"


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class RuleTriggeredEvent(RecordedEvent):
    __hash__ = None

    type: Literal[RuleEventKind.TRIGGERED] = field(default=RuleEventKind.TRIGGERED, kw_only=True)
    rule: str
    call_id: Identifier
    occurrence: PositiveInt
    actions: tuple[RuleAction, ...]
