from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol

from harnessed.errors import ConfigError

from .receipts import LiveReceipt
from .sender import LiveSender

if TYPE_CHECKING:
    from openai.resources.live.sideband import AsyncSidebandSessionResource

try:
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
        resource: Callable[[AsyncSidebandSessionResource], _Append],
        confirmation: type[Ack],
    ) -> None:
        self._sender = sender
        self._resource = resource
        self._confirmation = confirmation

    async def append(self, content: str, *, delegation_id: str | None = None) -> LiveReceipt[Ack]:
        async def issue(session: AsyncSidebandSessionResource, event_id: str) -> None:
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


class LiveControl:
    def __init__(self, sender: LiveSender) -> None:
        self._sender = sender
        self._input = InputAudio(sender)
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
        return self._input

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
        async with self._sender.write() as socket:
            await socket.send(event)

    async def close(
        self, *, timeout_seconds: float = _CLOSE_TIMEOUT_SECONDS
    ) -> live.SessionClosedEvent:
        async with asyncio.timeout(timeout_seconds):
            receipt = await self._sender.request_close()
            return await receipt.wait(timeout_seconds=timeout_seconds)
