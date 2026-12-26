import asyncio
from collections.abc import Iterable
from typing import NamedTuple

from harnessed.models import ImagePart, InputOrigin, TextPart, UserMessage

from .events import DelegationEvent, Speaker, SpeechEvent
from .quiet import QuietPeriod
from .transcript import ReceivedSpeech, Transcript
from .video import DelegationVideoDeltaEvent, VideoBuffer

_REQUEST_QUIET_SECONDS = 0.3
_REQUEST_LIMIT_SECONDS = 1.5


class SpokenRequest(NamedTuple):
    delegation_id: str
    message: UserMessage | None
    dialogue: str | None
    missing_video: bool
    event_ids: tuple[str, ...]


class _Speech:
    def __init__(self) -> None:
        self.event_ids: list[str] = []
        self._transcript = Transcript()

    def add(self, speech: ReceivedSpeech) -> None:
        self.event_ids.append(speech.event_id)
        self._transcript.add(speech.fragment)

    @property
    def utterances(self) -> tuple[SpeechEvent, ...]:
        return self._transcript.utterances


class RequestBuffer:
    def __init__(self) -> None:
        self._speech = _Speech()
        self._pending: dict[str, _Capture] = {}
        self._available = asyncio.Event()
        self._video = VideoBuffer()
        self._missed: DelegationEvent | None = None

    @property
    def dialogue(self) -> str:
        lines = [_dialogue(item.utterances) for item in self._pending.values()]
        lines.append(_dialogue(self._speech.utterances))
        return "\n".join(line for line in lines if line)

    def hear(self, speech: ReceivedSpeech) -> None:
        fragment = speech.fragment
        if fragment.speaker is Speaker.USER:
            if self._missed is not None and fragment.start_ms < self._missed.offset_ms:
                self.delegate(self._missed)
            for item in self._pending.values():
                if item.extend(speech):
                    return
        self._speech.add(speech)

    def delegate(self, event: DelegationEvent) -> None:
        if event.delegation_id in self._pending:
            return
        if self._pending:
            previous = next(reversed(self._pending.values()))
            previous.seal(self._speech)
        self._missed = None
        self._video.begin(event)
        self._pending[event.delegation_id] = _Capture(event, self._speech)
        self._speech = _Speech()
        self._available.set()

    def video(self, chunk: DelegationVideoDeltaEvent) -> None:
        self._video.append(chunk)

    async def next(self) -> SpokenRequest:
        await self._available.wait()
        delegation_id = next(iter(self._pending))
        item = self._pending[delegation_id]
        images = await self._video.take(delegation_id)
        await item.quiet.wait()
        del self._pending[delegation_id]
        request = item.resolve(images)
        if not self._pending:
            self._available.clear()
            if request.message is None and not request.missing_video:
                self._missed = item.event
        return request


class _Capture:
    def __init__(self, event: DelegationEvent, speech: _Speech) -> None:
        self.event = event
        self._speech = speech
        self._trailing: list[ReceivedSpeech] | None = [] if not event.video_frame_count else None
        self.quiet = QuietPeriod(_REQUEST_QUIET_SECONDS, limit_seconds=_REQUEST_LIMIT_SECONDS)
        self.quiet.restart()

    @property
    def utterances(self) -> tuple[SpeechEvent, ...]:
        return self._speech.utterances

    def resolve(self, images: tuple[ImagePart, ...] | None) -> SpokenRequest:
        self.seal(self._speech)
        spoken = self.utterances
        words = [event.text for event in spoken if event.speaker is Speaker.USER]
        dialogue = _dialogue(spoken) if len(words) < len(spoken) else None
        message = _message(" ".join(words), images)
        event_ids = tuple(self._speech.event_ids)
        return SpokenRequest(self.event.delegation_id, message, dialogue, images is None, event_ids)

    def seal(self, following: _Speech) -> None:
        if self._trailing is not None:
            for speech in self._trailing:
                following.add(speech)
            self._trailing = None

    def extend(self, speech: ReceivedSpeech) -> bool:
        if speech.fragment.start_ms < self.event.offset_ms:
            self._speech.add(speech)
        elif self._trailing is not None and self.quiet.active:
            self._trailing.append(speech)
        else:
            return False
        self.quiet.restart()
        return True


def _message(text: str, images: tuple[ImagePart, ...] | None) -> UserMessage | None:
    if images is None or not (text or images):
        return None
    if not images:
        return UserMessage(text, origin=InputOrigin.USER)
    content = (TextPart(text), *images) if text else images
    return UserMessage(content, origin=InputOrigin.USER)


def _dialogue(spoken: Iterable[SpeechEvent]) -> str:
    lines = [f"{event.speaker}: {event.text}" for event in spoken]
    return "\n".join(lines)
