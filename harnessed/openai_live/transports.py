from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING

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
from .control import LiveControl
from .native import LiveEvent, LiveReader
from .sender import LiveSender

if TYPE_CHECKING:
    from openai import APIError, AsyncOpenAI
    from openai.types.live import LiveCreateResponse

logger = logging.getLogger(__name__)

try:
    import openai
    from openai.types.live import ErrorEvent
    from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus
except ModuleNotFoundError as error:
    if error.name is None or error.name.partition(".")[0] not in ("openai", "websockets"):
        raise
    _HAS_OPENAI = False
else:
    _HAS_OPENAI = True

_ATTACH_DELAYS_SECONDS = (0.25, 0.5, 1.0, 2.0, 4.0)
_CLOSE_TIMEOUT_SECONDS = 5.0


class Sideband:
    def __init__(self, client: AsyncOpenAI, session_id: str, *, owned: bool) -> None:
        if not session_id.strip():
            raise ConfigError("A Live session ID is required")
        self.sender = LiveSender(session_id)
        self.control = LiveControl(self.sender)
        self.owned = owned
        self._client = client

    async def events(self, reader: LiveReader) -> AsyncGenerator[LiveEvent]:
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
                            received = reader(socket, raw)
                            if received is None:
                                continue
                            if not isinstance(received, ErrorEvent):
                                failures = 0
                            yield received
            except (ConnectionClosed, InvalidHandshake, OSError) as error:
                raise_if_denied(error)
                logger.info("The connection to the voice conversation dropped: %s", error)

    async def hangup(self) -> None:
        if not self.owned:
            return
        try:
            async with asyncio.timeout(_CLOSE_TIMEOUT_SECONDS):
                await self._client.live.sessions.hangup(self.sender.session_id)
        except openai.NotFoundError:
            logger.debug("The voice conversation had already ended")
        except (openai.APIError, TimeoutError) as error:
            logger.warning("Could not close the voice conversation: %s", error)


async def create_webrtc(
    client: AsyncOpenAI, config: LiveSessionConfig, offer: str
) -> LiveCreateResponse:
    try:
        return await client.live.create(
            session=config.media(), transport={"type": "webrtc", "sdp": offer}
        )
    except openai.APIError as error:
        raise _provider_error(error) from error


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


def raise_if_denied(error: Exception) -> None:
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
