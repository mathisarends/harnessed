from operator import attrgetter
from typing import NamedTuple
from uuid import uuid4

from .events import Speaker, SpeechDeltaEvent, SpeechEvent

_PAUSE_MS = 1_000
_TURN_CHANGE_MS = 300


class SpeechFragment(NamedTuple):
    speaker: Speaker
    text: str
    start_ms: int
    end_ms: int


class ReceivedSpeech(NamedTuple):
    event_id: str
    fragment: SpeechFragment


class Transcript:
    def __init__(self) -> None:
        self._open: dict[Speaker, _Utterance] = {}
        self._finished: list[SpeechEvent] = []

    @property
    def utterances(self) -> tuple[SpeechEvent, ...]:
        growing = [utterance.event() for utterance in self._open.values()]
        spoken = [event for event in (*self._finished, *growing) if event.text]
        return tuple(sorted(spoken, key=attrgetter("start_ms")))

    def add(self, fragment: SpeechFragment) -> tuple[SpeechEvent | SpeechDeltaEvent, ...]:
        finished: list[SpeechEvent] = []
        for speaker, utterance in tuple(self._open.items()):
            limit_ms = _PAUSE_MS if speaker is fragment.speaker else _TURN_CHANGE_MS
            if fragment.start_ms - utterance.end_ms >= limit_ms:
                finished.extend(self.finish(speaker))
        utterance = self._open.get(fragment.speaker)
        if utterance is None:
            utterance = _Utterance(fragment)
            self._open[fragment.speaker] = utterance
        utterance.add(fragment)
        delta = SpeechDeltaEvent(*fragment, utterance_id=utterance.id)
        return (*finished, delta)

    def finish(self, speaker: Speaker) -> tuple[SpeechEvent, ...]:
        utterance = self._open.pop(speaker, None)
        if utterance is None:
            return ()
        event = utterance.event()
        if not event.text:
            return ()
        self._finished.append(event)
        return (event,)


class _Utterance:
    def __init__(self, first: SpeechFragment) -> None:
        self.id = uuid4().hex
        self._speaker = first.speaker
        self._parts: list[str] = []
        self._start_ms = first.start_ms
        self.end_ms = first.end_ms

    def add(self, fragment: SpeechFragment) -> None:
        self._parts.append(fragment.text)
        self._start_ms = min(self._start_ms, fragment.start_ms)
        self.end_ms = max(self.end_ms, fragment.end_ms)

    def event(self) -> SpeechEvent:
        text = "".join(self._parts).strip()
        return SpeechEvent(self._speaker, text, self._start_ms, self.end_ms, self.id)
