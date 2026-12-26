from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Self, cast

from harnessed.errors import (
    AuthError,
    ConfigError,
    ExtraNotInstalled,
    InvalidRequest,
    ProviderError,
    ProviderUnavailable,
    RateLimited,
    SessionClosed,
)

from .config import LiveSessionConfig
from .control import LiveControl
from .ending import VoiceEnded, VoiceEndReason
from .events import DelegationEvent, Speaker
from .native import LiveEvent, LiveReader, Observers
from .outbox import ReplyChannel, VoiceOutbox
from .sender import LiveSender
from .transcript import SpeechFragment

if TYPE_CHECKING:
    from openai import APIError, AsyncOpenAI
    from openai.types.live import MediaSessionConfigParam

logger = logging.getLogger(__name__)

try:
    import openai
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
    from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus
except ModuleNotFoundError as error:
    if error.name is None or error.name.partition(".")[0] not in ("openai", "websockets"):
        raise
    _HAS_OPENAI = False
else:
    _HAS_OPENAI = True

_ATTACH_DELAYS_SECONDS = (0.25, 0.5, 1.0, 2.0, 4.0)
_CLOSE_TIMEOUT_SECONDS = 5.0
_END_REASONS = {
    "close_requested": VoiceEndReason.CLOSE_REQUESTED,
    "remote_hangup": VoiceEndReason.USER_LEFT,
    "expired": VoiceEndReason.EXPIRED,
    "content": VoiceEndReason.CONTENT,
    "connection_lost": VoiceEndReason.CONNECTION_LOST,
}


type ConversationEvent = SpeechFragment | DelegationEvent | VoiceEnded


class LiveConnection:
    def __init__(
        self, client: AsyncOpenAI, session_id: str, *, sdp_answer: str, observers: Observers
    ) -> None:
        self.sdp_answer = sdp_answer
        self.sender = LiveSender(session_id)
        self.control = LiveControl(self.sender)
        self._client = client
        self._reader = LiveReader(observers)

    @classmethod
    async def open(
        cls, client: AsyncOpenAI, config: LiveSessionConfig, *, offer: str, observers: Observers
    ) -> Self:
        session = cast("MediaSessionConfigParam", config.model_dump(mode="json"))
        try:
            created = await client.live.create(
                session=session, transport={"type": "webrtc", "sdp": offer}
            )
        except openai.APIError as error:
            raise _provider_error(error) from error
        return cls(
            client, created.session.id, sdp_answer=created.transport.sdp, observers=observers
        )

    async def events(self) -> AsyncGenerator[ConversationEvent]:
        failures = 0
        while failures <= len(_ATTACH_DELAYS_SECONDS):
            if failures:
                await asyncio.sleep(_ATTACH_DELAYS_SECONDS[failures - 1])
            failures += 1
            try:
                async with self._client.live.sideband.connect(
                    session_id=self.sender.session_id
                ) as socket:
                    with self.sender.bind(socket):
                        while True:
                            raw = await socket.recv_bytes()
                            received = self._reader(socket, raw)
                            if received is None:
                                continue
                            if not isinstance(received, ErrorEvent):
                                failures = 0
                            event = self._read(received)
                            if event is not None:
                                yield event
            except (ConnectionClosed, InvalidHandshake, OSError) as error:
                _raise_if_denied(error)
                logger.info("The connection to the voice conversation dropped: %s", error)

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
        if not self.sender.attached:
            return False
        try:
            await self.sender.request_close()
        except (ProviderUnavailable, SessionClosed):
            return False
        return True

    async def close(self) -> None:
        try:
            async with asyncio.timeout(_CLOSE_TIMEOUT_SECONDS):
                await self._client.live.sessions.hangup(self.sender.session_id)
        except openai.NotFoundError:
            logger.debug("The voice conversation had already ended")
        except (openai.APIError, TimeoutError) as error:
            logger.warning("Could not close the voice conversation: %s", error)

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
            case InputTranscriptDeltaEvent():
                return SpeechFragment(Speaker.USER, event.delta, event.start_ms, event.end_ms)
            case OutputTranscriptDeltaEvent():
                return SpeechFragment(Speaker.VOICE, event.delta, event.start_ms, event.end_ms)
            case DelegationCreatedEvent() if event.delegation.target == "client":
                return DelegationEvent(event.delegation.id, event.offset_ms)
            case SessionUsageUpdatedEvent(usage=usage):
                self.sender.usage = usage
            case SessionClosedEvent(reason=reason, usage=usage):
                self.sender.usage = usage
                self.sender.finish(event)
                return VoiceEnded(_END_REASONS.get(reason, VoiceEndReason.UNKNOWN), usage, event)
            case ErrorEvent(error=problem):
                self.sender.reject(event)
                logger.warning("The voice conversation reported an error: %s", problem.message)
        return None


def require_openai() -> None:
    if not _HAS_OPENAI:
        raise ExtraNotInstalled(
            "Install the openai-live extra with: uv add 'harnessed[openai-live]'"
        )


def create_client() -> AsyncOpenAI:
    try:
        return openai.AsyncOpenAI()
    except openai.OpenAIError as error:
        raise ConfigError(str(error)) from error


def _raise_if_denied(error: Exception) -> None:
    if isinstance(error, InvalidStatus) and error.response.status_code in (401, 403):
        status = error.response.status_code
        raise AuthError(
            "OpenAI denied access to the voice conversation", status_code=status
        ) from error


def _provider_error(error: APIError) -> ProviderError:
    status = error.status_code if isinstance(error, openai.APIStatusError) else None
    match error:
        case openai.AuthenticationError() | openai.PermissionDeniedError():
            kind = AuthError
        case openai.RateLimitError():
            kind = RateLimited
        case openai.APIStatusError() if error.status_code < 500:
            kind = InvalidRequest
        case _:
            kind = ProviderUnavailable
    return kind(f"Could not start the voice conversation: {error.message}", status_code=status)
