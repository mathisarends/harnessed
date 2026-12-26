from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from openai.types.live import SessionClosedEvent, SessionUsage


class VoiceEndReason(StrEnum):
    DETACHED = "detached"
    CLOSE_REQUESTED = "close_requested"
    USER_LEFT = "user_left"
    EXPIRED = "expired"
    CONTENT = "content"
    CONNECTION_LOST = "connection_lost"
    UNKNOWN = "unknown"


class VoiceEnded(NamedTuple):
    reason: VoiceEndReason
    usage: SessionUsage | None
    closed: SessionClosedEvent | None = None
