from enum import StrEnum

from harnessed.events import RecordedEvent
from harnessed.events.authoring import event
from harnessed.models import JSONMapping


class AutopilotEventKind(StrEnum):
    DECISION = "autopilot.decision"


@event(AutopilotEventKind.DECISION)
class AutopilotDecisionEvent(RecordedEvent):
    state: JSONMapping
    questions: tuple[JSONMapping, ...]
    answers: tuple[JSONMapping, ...]
    model: str
    input_tokens: int
