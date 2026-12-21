from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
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

from .connection import CallEnded, CallEndReason
from .events import SpeechDeltaEvent, SpeechEvent
from .transcript import Transcript

if TYPE_CHECKING:
    from harnessed.runtime.session import Session


@dataclass(frozen=True, slots=True)
class CallResult:
    reason: CallEndReason
    duration_seconds: float
    transcript: tuple[SpeechEvent, ...]


class CallFeed:
    def __init__(self, transcript: Transcript, *, buffer_size: int) -> None:
        self.transcript = transcript
        self._projection = StreamProjection()
        self._events: EventBuffer[StreamItem[Any] | None] = EventBuffer(buffer_size, merge=_merge)
        loop = asyncio.get_running_loop()
        self._outcome: asyncio.Future[CallResult | Exception] = loop.create_future()

    def publish(self, event: RecordedEvent | TransientEvent) -> None:
        if isinstance(event, TurnStartedEvent):
            self._projection = StreamProjection()
        item = self._projection.project(event)
        if item is not None:
            self._events.put(item)
        if isinstance(event, TurnEndedEvent):
            self._events.put(SessionStatusChangedEvent(SessionStatus.IDLE))

    def finish(self, outcome: CallEnded | Exception) -> None:
        if isinstance(outcome, Exception):
            self._outcome.set_result(outcome)
        else:
            transcript = self.transcript.utterances
            self._outcome.set_result(CallResult(*outcome, transcript=transcript))
        self._events.put(None)

    async def next(self) -> StreamItem[Any] | None:
        event = await self._events.get()
        if event is None:
            self._events.put(None)
        return event

    async def result(self) -> CallResult:
        outcome = await asyncio.shield(self._outcome)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class VoiceCall:
    def __init__(self, session: Session, feed: CallFeed, *, answer: str) -> None:
        self.session = session
        self.answer = answer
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

    async def result(self) -> CallResult:
        return await self._feed.result()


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
