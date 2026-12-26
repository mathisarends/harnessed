from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol, override

from harnessed.errors import ConfigError

from .audio import encode_audio
from .receipts import LiveReceipt
from .sender import LiveSender

if TYPE_CHECKING:
    from .native import SessionResource

try:
    from openai.resources.live.live import AsyncLiveConnection
    from openai.types import live
except ModuleNotFoundError as error:
    if error.name != "openai":
        raise

_CLOSE_TIMEOUT_SECONDS = 5.0


class _Append(Protocol):
    async def append(self, *, content: str, delegation_id: str | None, event_id: str) -> None:
        """A null delegation ID addresses the whole conversation."""
        ...


# smelt: ignore-next[idioms/prefer-callable-instance] -- Preserve the OpenAI channel.append API.
class LiveChannel[Ack]:
    def __init__(
        self,
        sender: LiveSender,
        resource: Callable[[SessionResource], _Append],
        confirmation: type[Ack],
    ) -> None:
        self._sender = sender
        self._resource = resource
        self._confirmation = confirmation

    async def append(self, content: str, *, delegation_id: str | None = None) -> LiveReceipt[Ack]:
        async def issue(session: SessionResource, event_id: str) -> None:
            channel = self._resource(session)
            await channel.append(content=content, delegation_id=delegation_id, event_id=event_id)

        return await self._sender.command(self._confirmation, issue)


class InputAudio:
    def __init__(self, sender: LiveSender) -> None:
        self._sender = sender

    async def mute(self) -> LiveReceipt[live.InputAudioMutedEvent]:
        return await self._sender.command(
            live.InputAudioMutedEvent,
            lambda session, event_id: session.input_audio.mute(event_id=event_id),
        )

    async def unmute(self) -> LiveReceipt[live.InputAudioUnmutedEvent]:
        return await self._sender.command(
            live.InputAudioUnmutedEvent,
            lambda session, event_id: session.input_audio.unmute(event_id=event_id),
        )


class SocketInputAudio(InputAudio):
    def __init__(self, sender: LiveSender, *, pcm: bool) -> None:
        super().__init__(sender)
        self._pcm = pcm

    async def append(self, chunk: bytes) -> None:
        audio = encode_audio(chunk, pcm=self._pcm)
        async with self._sender.write() as socket:
            if not isinstance(socket, AsyncLiveConnection):
                raise ConfigError("Input audio requires a primary WebSocket")
            await socket.session.input_audio.append(audio=audio)


class LiveControl:
    def __init__(self, sender: LiveSender) -> None:
        self._sender = sender
        self.instructions = LiveChannel(
            sender, lambda session: session.instructions, live.InstructionsAppendedEvent
        )
        self.thinking = LiveChannel(
            sender, lambda session: session.thinking, live.ThinkingAppendedEvent
        )
        self.commentary = LiveChannel(
            sender, lambda session: session.commentary, live.CommentaryAppendedEvent
        )

    @property
    def session_id(self) -> str:
        return self._sender.session_id

    @property
    def usage(self) -> live.SessionUsage | None:
        return self._sender.usage

    @property
    def input_audio(self) -> InputAudio:
        return InputAudio(self._sender)

    async def update(
        self, session: live.SessionUpdateConfigParam
    ) -> LiveReceipt[live.SessionUpdatedEvent]:
        return await self._sender.command(
            live.SessionUpdatedEvent,
            lambda target, event_id: target.update(session=session, event_id=event_id),
        )

    async def send(self, event: live.ConnectClientEventParam) -> None:
        if event["type"] == "session.close":
            raise ConfigError("End the conversation with live.close()")
        if event["type"] in ("session.start", "session.input_audio.append"):
            raise ConfigError("VoiceAgent owns session startup and audio framing")
        async with self._sender.write() as socket:
            if isinstance(socket, AsyncLiveConnection):
                if event["type"] == "transport.dtmf.send":
                    raise ConfigError("DTMF requires a SIP sideband")
                await socket.send(event)
            else:
                await socket.send(event)

    async def close(
        self, *, timeout_seconds: float = _CLOSE_TIMEOUT_SECONDS
    ) -> live.SessionClosedEvent:
        async with asyncio.timeout(timeout_seconds):
            receipt = await self._sender.request_close()
            return await receipt.wait(timeout_seconds=timeout_seconds)


class SocketControl(LiveControl):
    def __init__(self, sender: LiveSender, *, pcm: bool) -> None:
        super().__init__(sender)
        self._microphone = SocketInputAudio(sender, pcm=pcm)

    @property
    @override
    def input_audio(self) -> SocketInputAudio:
        return self._microphone
