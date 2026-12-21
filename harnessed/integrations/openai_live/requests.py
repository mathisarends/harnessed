from typing import NamedTuple

from .events import Speaker
from .transcript import SpeechFragment, Transcript


class SpokenRequest(NamedTuple):
    text: str
    dialogue: str | None


class UnsentSpeech:
    def __init__(self) -> None:
        self._transcript = Transcript()

    @property
    def dialogue(self) -> str:
        lines = [f"{event.speaker}: {event.text}" for event in self._transcript.utterances]
        return "\n".join(lines)

    def add(self, fragment: SpeechFragment) -> None:
        self._transcript.add(fragment)

    def take(self) -> SpokenRequest | None:
        spoken = self._transcript.utterances
        words = [event.text for event in spoken if event.speaker is Speaker.CALLER]
        if not words:
            return None
        text = " ".join(words)
        dialogue = self.dialogue if len(words) < len(spoken) else None
        self._transcript = Transcript()
        return SpokenRequest(text, dialogue)
