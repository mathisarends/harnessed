from dataclasses import dataclass

from harnessed.models import UserMessage


@dataclass(frozen=True, slots=True)
class SpeechStarted:
    """A playback interruption independent of a transcript."""


@dataclass(frozen=True, slots=True)
class Withdrawn:
    call_ids: tuple[str, ...]


type Notice = UserMessage | SpeechStarted | Withdrawn
