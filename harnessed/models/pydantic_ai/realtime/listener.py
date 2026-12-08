from dataclasses import dataclass
from typing import Protocol

from harnessed.models.messages import UserMessage


@dataclass(frozen=True, slots=True)
class SpeechStarted:
    """The provider heard the user start speaking."""


type Notice = UserMessage | SpeechStarted


class RealtimeListener(Protocol):
    """What a live conversation tells its application, in the order it happened.

    The link awaits each call before the next, apart from the connection's
    reader, so a slow listener delays notices but never the conversation.
    """

    async def heard(self, message: UserMessage) -> None:
        """Receive a spoken user turn as the message that records its transcript."""
        ...

    async def speech_started(self) -> None:
        """Learn that the user started speaking, so the application stops playback."""
        ...
