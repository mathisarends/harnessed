from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import TYPE_CHECKING

from harnessed.errors import ProviderUnavailable, SessionClosed

from .ending import VoiceEnded, VoiceEndReason
from .events import DelegationEvent, Speaker
from .native import LiveEvent, LiveReader
from .outbox import ReplyChannel, VoiceOutbox
from .replay import SubmittedRequests
from .transcript import ReceivedSpeech, SpeechFragment
from .transports import Sideband
from .video import DelegatedMedia, DelegationVideoDeltaEvent

if TYPE_CHECKING:
    from .primary import Primary

logger = logging.getLogger(__name__)

try:
    from openai.types.live import (
        CommentaryAppendedEvent,
        DelegationCreatedEvent,
        ErrorEvent,
        InputAudioMutedEvent,
        InputAudioUnmutedEvent,
        InputTranscriptDeltaEvent,
        InstructionsAppendedEvent,
        OutputTranscriptDeltaEvent,
        SessionClosedEvent,
        SessionUpdatedEvent,
        SessionUsageUpdatedEvent,
        ThinkingAppendedEvent,
    )
except ModuleNotFoundError as error:
    if error.name != "openai":
        raise

_END_REASONS = {
    "close_requested": VoiceEndReason.CLOSE_REQUESTED,
    "remote_hangup": VoiceEndReason.USER_LEFT,
    "expired": VoiceEndReason.EXPIRED,
    "content": VoiceEndReason.CONTENT,
    "connection_lost": VoiceEndReason.CONNECTION_LOST,
}


type ConversationEvent = ReceivedSpeech | DelegationEvent | DelegationVideoDeltaEvent | VoiceEnded


class LiveConnection:
    def __init__(
        self, transport: Sideband | Primary, reader: LiveReader, *, submitted: SubmittedRequests
    ) -> None:
        self._transport = transport
        self._reader = reader
        self.submitted = submitted
        self.sender = transport.sender
        self.control = transport.control
        self._ended: VoiceEnded | None = None

    async def events(self) -> AsyncGenerator[ConversationEvent]:
        async with aclosing(self._transport.events(self._reader)) as events:
            async for received in events:
                event = self._read(received)
                if event is not None:
                    yield event

    async def deliver(self, outbox: VoiceOutbox) -> None:
        while True:
            reply = await outbox.next()
            channel = (
                self.control.commentary
                if reply.channel is ReplyChannel.SPOKEN
                else self.control.thinking
            )
            try:
                await channel.append(reply.text, delegation_id=reply.delegation_id)
            except SessionClosed:
                return

    async def request_close(self) -> bool:
        if self._ended is not None:
            return True
        if not self._transport.owned or not self.sender.attached:
            return False
        try:
            await self.sender.request_close()
        except (ProviderUnavailable, SessionClosed):
            return False
        return True

    async def close(self) -> None:
        if self._ended is None and isinstance(self._transport, Sideband):
            await self._transport.hangup()

    def local_end(self) -> VoiceEnded:
        if self._ended is not None:
            return self._ended
        reason = (
            VoiceEndReason.CLOSE_REQUESTED if self._transport.owned else VoiceEndReason.DETACHED
        )
        return VoiceEnded(reason, self.sender.usage)

    def finish(self) -> None:
        self.sender.finish()

    def _read(self, event: LiveEvent) -> ConversationEvent | None:
        match event:
            case (
                InstructionsAppendedEvent()
                | ThinkingAppendedEvent()
                | CommentaryAppendedEvent()
                | InputAudioMutedEvent()
                | InputAudioUnmutedEvent()
                | SessionUpdatedEvent()
            ):
                self.sender.confirm(event.client_event_id, event)
            case InputTranscriptDeltaEvent() | OutputTranscriptDeltaEvent():
                return self._speech(event)
            case DelegationCreatedEvent() if event.delegation.target == "client":
                if self.submitted.contains(event.delegation.id):
                    return None
                media = DelegatedMedia.model_validate(event.delegation)
                return DelegationEvent(
                    event.delegation.id, event.offset_ms, media.video_frame_count
                )
            case DelegationVideoDeltaEvent():
                return event
            case SessionUsageUpdatedEvent(usage=usage):
                self.sender.usage = usage
            case SessionClosedEvent(reason=reason, usage=usage):
                self.sender.usage = usage
                self._ended = VoiceEnded(
                    _END_REASONS.get(reason, VoiceEndReason.UNKNOWN), usage, event
                )
                self.sender.finish(event)
                return self._ended
            case ErrorEvent(error=problem):
                self.sender.reject(event)
                logger.warning("The voice conversation reported an error: %s", problem.message)
        return None

    def _speech(
        self, event: InputTranscriptDeltaEvent | OutputTranscriptDeltaEvent
    ) -> ReceivedSpeech | None:
        if self.submitted.consumed(event.event_id):
            return None
        speaker = Speaker.USER if isinstance(event, InputTranscriptDeltaEvent) else Speaker.VOICE
        fragment = SpeechFragment(speaker, event.delta, event.start_ms, event.end_ms)
        return ReceivedSpeech(event.event_id, fragment)
