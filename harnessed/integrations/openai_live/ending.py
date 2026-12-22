from enum import StrEnum
from typing import NamedTuple


class VoiceEndReason(StrEnum):
    CLOSE_REQUESTED = "close_requested"
    USER_LEFT = "user_left"
    EXPIRED = "expired"
    CONTENT = "content"
    CONNECTION_LOST = "connection_lost"
    UNKNOWN = "unknown"


class VoiceEnded(NamedTuple):
    reason: VoiceEndReason
    duration_seconds: float
