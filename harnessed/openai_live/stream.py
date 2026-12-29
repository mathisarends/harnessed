from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Self

from harnessed.events import (
    RecordedEvent,
    SessionStatus,
    SessionStatusChangedEvent,
    TransientEvent,
    TurnEndedEvent,
    TurnStartedEvent,
)
from harnessed.events.deltas import coalesce_deltas
from harnessed.events.stream import StreamItem
from harnessed.runtime.streaming import StreamProjection
from harnessed.sessions.buffering import EventBuffer

from .control import LiveControl, SocketControl
from .ending import VoiceEnded, VoiceEndReason
from .events import SpeechDeltaEvent, SpeechEvent
from .transcript import Transcript

if TYPE_CHECKING:
    from openai.types.live import SessionClosedEvent, SessionStartedEvent, SessionUsage

    from harnessed.runtime.session import Session


@dataclass(frozen=True, slots=True)
class VoiceResult:
    reason: VoiceEndReason
    duration_seconds: float
    transcript: tuple[SpeechEvent, ...]
    usage: SessionUsage | None = field(default=None, kw_only=True, hash=False)
    closed: SessionClosedEvent | None = field(default=None, kw_only=True, hash=False, repr=False)


class EventFeed:
    def __init__(self, transcript: Transcript, *, buffer_size: int) -> None:
        self.transcript = transcript
        self._project = StreamProjection()
        self._events: EventBuffer[StreamItem[Any] | None] = EventBuffer(buffer_size, merge=_merge)
        loop = asyncio.get_running_loop()
        self._outcome: asyncio.Future[VoiceResult | Exception] = loop.create_future()

    def publish(self, event: RecordedEvent | TransientEvent) -> None:
        if isinstance(event, TurnStartedEvent):
            self._project = StreamProjection()
        item = self._project(event)
        if item is not None:
            self._events.put(item)
        if isinstance(event, TurnEndedEvent):
            self._events.put(SessionStatusChangedEvent(SessionStatus.IDLE))

    def finish(self, outcome: VoiceEnded | Exception) -> None:
        if isinstance(outcome, Exception):
            self._outcome.set_result(outcome)
        else:
            result = VoiceResult(
                outcome.reason,
                outcome.usage.seconds if outcome.usage is not None else 0.0,
                self.transcript.utterances,
                usage=outcome.usage,
                closed=outcome.closed,
            )
            self._outcome.set_result(result)
        self._events.put(None)

    async def next(self) -> StreamItem[Any] | None:
        event = await self._events.get()
        if event is None:
            self._events.put(None)
        return event

    async def result(self) -> VoiceResult:
        outcome = await asyncio.shield(self._outcome)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class VoiceConversation[Control: LiveControl]:
    def __init__(self, session: Session, feed: EventFeed, *, live: Control) -> None:
        self.session = session
        self.live = live
        self._feed = feed

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> StreamItem[Any]:
        event = await self._feed.next()
        if event is None:
            await self._feed.result()
            raise StopAsyncIteration
        return event

    @property
    def transcript(self) -> tuple[SpeechEvent, ...]:
        return self._feed.transcript.utterances

    async def result(self) -> VoiceResult:
        return await self._feed.result()


class VoiceStream(VoiceConversation[LiveControl]):
    def __init__(
        self, session: Session, feed: EventFeed, *, sdp_answer: str, live: LiveControl
    ) -> None:
        super().__init__(session, feed, live=live)
        self.sdp_answer = sdp_answer


class SocketVoiceStream(VoiceConversation[SocketControl]):
    def __init__(
        self,
        session: Session,
        feed: EventFeed,
        *,
        started: SessionStartedEvent,
        live: SocketControl,
    ) -> None:
        super().__init__(session, feed, live=live)
        self.started = started


def _merge(
    previous: StreamItem[Any] | None, event: StreamItem[Any] | None
) -> StreamItem[Any] | None:
    if (
        isinstance(previous, SpeechDeltaEvent)
        and isinstance(event, SpeechDeltaEvent)
        and previous.utterance_id == event.utterance_id
    ):
        return replace(
            event,
            text=previous.text + event.text,
            start_ms=min(previous.start_ms, event.start_ms),
            end_ms=max(previous.end_ms, event.end_ms),
        )
    return coalesce_deltas(previous, event)
