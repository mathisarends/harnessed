from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import TYPE_CHECKING, Self

from harnessed.errors import ProviderError, ProviderUnavailable

from .config import LiveSessionConfig
from .control import SocketControl
from .errors import LiveCommandError
from .native import LiveEvent, LiveReader
from .sender import LiveSender
from .transports import raise_if_denied

if TYPE_CHECKING:
    from openai import AsyncOpenAI
    from openai.resources.live.live import AsyncLiveConnection
    from openai.types.live import AudioFormatParam

try:
    from openai.types.live import (
        ErrorEvent,
        SessionClosedEvent,
        SessionResource,
        SessionStartedEvent,
    )
    from websockets.exceptions import ConnectionClosed, InvalidHandshake
except ModuleNotFoundError as error:
    if error.name not in ("openai", "websockets"):
        raise

_START_TIMEOUT_SECONDS = 30.0


class Primary:
    owned = True

    def __init__(
        self, socket: AsyncLiveConnection, started: SessionStartedEvent, *, pcm: bool
    ) -> None:
        self.started = started
        self.sender = LiveSender(started.session.id)
        self.control = SocketControl(self.sender, pcm=pcm)
        self._socket = socket

    @classmethod
    @asynccontextmanager
    async def open(
        cls,
        client: AsyncOpenAI,
        config: LiveSessionConfig,
        *,
        reader: LiveReader,
        audio_format: AudioFormatParam,
    ) -> AsyncGenerator[Self]:
        session = config.primary(audio_format)
        async with AsyncExitStack() as stack:
            try:
                async with asyncio.timeout(_START_TIMEOUT_SECONDS):
                    socket = await stack.enter_async_context(client.live.connect())
                    await socket.session.start(session=session)
                    started = await _started(socket, reader)
            except TimeoutError as error:
                raise ProviderUnavailable("Timed out starting the Live WebSocket") from error
            except (ConnectionClosed, InvalidHandshake, OSError) as error:
                raise_if_denied(error)
                raise ProviderUnavailable("Could not start the Live WebSocket") from error
            primary = cls(socket, started, pcm=audio_format["type"] == "audio/pcm")
            with primary.sender.bind(socket):
                yield primary

    async def events(self, reader: LiveReader) -> AsyncGenerator[LiveEvent]:
        try:
            while True:
                raw = await self._socket.recv_bytes()
                event = reader(self._socket, raw)
                if event is not None:
                    yield event
        except (ConnectionClosed, OSError) as error:
            raise ProviderUnavailable("The primary Live WebSocket was lost") from error


async def _started(socket: AsyncLiveConnection, reader: LiveReader) -> SessionStartedEvent:
    while True:
        raw = await socket.recv_bytes()
        event = reader(socket, raw)
        match event:
            case SessionStartedEvent(session=SessionResource(id=str(session_id))) if session_id:
                return event
            case SessionStartedEvent():
                raise ProviderError("Live sent session.started without a session ID")
            case ErrorEvent():
                raise LiveCommandError(event)
            case SessionClosedEvent(reason=reason):
                raise ProviderError(f"Live closed before session.started: {reason}")
