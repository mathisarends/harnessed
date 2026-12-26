from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress
from typing import TYPE_CHECKING, Self, cast

from harnessed.errors import (
    AuthError,
    ConfigError,
    ExtraNotInstalled,
    InvalidRequest,
    ProviderError,
    ProviderUnavailable,
    RateLimited,
)

from .config import LiveSessionConfig
from .ending import VoiceEnded, VoiceEndReason
from .events import DelegationEvent, Speaker
from .outbox import Reply, ReplyChannel, VoiceOutbox
from .transcript import SpeechFragment

if TYPE_CHECKING:
    from openai import APIError, AsyncOpenAI
    from openai.resources.live.sideband import AsyncSidebandConnection
    from openai.types.live import MediaSessionConfigParam, SessionUsage
    from openai.types.live.connect_server_event import ConnectServerEvent

logger = logging.getLogger(__name__)

try:
    import openai
    from openai.types.live import (
        DelegationCreatedEvent,
        ErrorEvent,
        InputTranscriptDeltaEvent,
        OutputTranscriptDeltaEvent,
        SessionClosedEvent,
        SessionUsageUpdatedEvent,
    )
    from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus
except ModuleNotFoundError as error:
    if error.name is None or error.name.partition(".")[0] not in ("openai", "websockets"):
        raise
    _HAS_OPENAI = False
else:
    _HAS_OPENAI = True

_ATTACH_DELAYS_SECONDS = (0.25, 0.5, 1.0, 2.0, 4.0)
_RESEND_DELAY_SECONDS = 0.1
_CLOSE_TIMEOUT_SECONDS = 5.0
_END_REASONS = {
    "close_requested": VoiceEndReason.CLOSE_REQUESTED,
    "remote_hangup": VoiceEndReason.USER_LEFT,
    "expired": VoiceEndReason.EXPIRED,
    "content": VoiceEndReason.CONTENT,
    "connection_lost": VoiceEndReason.CONNECTION_LOST,
}


type LiveEvent = SpeechFragment | DelegationEvent | VoiceEnded


class LiveConnection:
    def __init__(self, client: AsyncOpenAI, session_id: str, *, sdp_answer: str) -> None:
        self.sdp_answer = sdp_answer
        self.usage: SessionUsage | None = None
        self._client = client
        self._session_id = session_id
        self._sideband: AsyncSidebandConnection | None = None
        self._attached = asyncio.Event()
        self._received: set[str] = set()

    @classmethod
    async def open(cls, client: AsyncOpenAI, config: LiveSessionConfig, *, offer: str) -> Self:
        session = cast("MediaSessionConfigParam", config.model_dump(mode="json"))
        try:
            created = await client.live.create(
                session=session, transport={"type": "webrtc", "sdp": offer}
            )
        except openai.APIError as error:
            raise _provider_error(error) from error
        return cls(client, created.session.id, sdp_answer=created.transport.sdp)

    async def events(self) -> AsyncGenerator[LiveEvent]:
        failures = 0
        while failures <= len(_ATTACH_DELAYS_SECONDS):
            if failures:
                await asyncio.sleep(_ATTACH_DELAYS_SECONDS[failures - 1])
            failures += 1
            try:
                async with self._attach() as sideband:
                    async for received in sideband:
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
            await self._send(reply)

    async def request_close(self) -> bool:
        if self._sideband is None:
            return False
        try:
            await self._sideband.session.close()
        except ConnectionClosed:
            return False
        return True

    async def close(self) -> None:
        try:
            async with asyncio.timeout(_CLOSE_TIMEOUT_SECONDS):
                await self._client.live.sessions.hangup(self._session_id)
        except openai.NotFoundError:
            logger.debug("The voice conversation had already ended")
        except (openai.APIError, TimeoutError) as error:
            logger.warning("Could not close the voice conversation: %s", error)

    @asynccontextmanager
    async def _attach(self) -> AsyncGenerator[AsyncSidebandConnection]:
        async with self._client.live.sideband.connect(session_id=self._session_id) as sideband:
            self._sideband = sideband
            self._attached.set()
            try:
                yield sideband
            finally:
                self._attached.clear()
                self._sideband = None

    async def _send(self, reply: Reply) -> None:
        while True:
            await self._attached.wait()
            if self._sideband is None:
                continue
            session = self._sideband.session
            channel = (
                session.commentary if reply.channel is ReplyChannel.SPOKEN else session.thinking
            )
            with suppress(ConnectionClosed):
                await channel.append(content=reply.text, delegation_id=reply.delegation_id)
                return
            await asyncio.sleep(_RESEND_DELAY_SECONDS)

    def _read(self, event: ConnectServerEvent) -> LiveEvent | None:
        match event:
            case (
                InputTranscriptDeltaEvent()
                | OutputTranscriptDeltaEvent()
                | DelegationCreatedEvent()
            ) if event.event_id in self._received:
                return None
            case InputTranscriptDeltaEvent():
                self._received.add(event.event_id)
                return SpeechFragment(Speaker.USER, event.delta, event.start_ms, event.end_ms)
            case OutputTranscriptDeltaEvent():
                self._received.add(event.event_id)
                return SpeechFragment(Speaker.VOICE, event.delta, event.start_ms, event.end_ms)
            case DelegationCreatedEvent() if event.delegation.target == "client":
                self._received.add(event.event_id)
                return DelegationEvent(event.delegation.id, event.offset_ms)
            case SessionUsageUpdatedEvent(usage=usage):
                self.usage = usage
            case SessionClosedEvent(reason=reason, usage=usage):
                self.usage = usage
                return VoiceEnded(_END_REASONS.get(reason, VoiceEndReason.UNKNOWN), usage, event)
            case ErrorEvent(error=problem):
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
