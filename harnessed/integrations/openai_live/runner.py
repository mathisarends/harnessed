from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import aclosing, asynccontextmanager, suppress
from typing import TYPE_CHECKING

from harnessed.errors import ProviderUnavailable, SessionClosed

from .connection import LiveConnection
from .ending import VoiceEnded
from .events import DelegationEvent, VoiceDeliveryFailedEvent
from .outbox import VoiceOutbox
from .plugins import SpokenRequests, Transcription
from .stream import EventFeed
from .transcript import ReceivedSpeech
from .video import DelegationVideoDeltaEvent

if TYPE_CHECKING:
    from harnessed.runtime.session import Session

_FINISH_TIMEOUT_SECONDS = 5.0


class VoiceRunner:
    def __init__(
        self, session: Session, connection: LiveConnection, *, outbox: VoiceOutbox
    ) -> None:
        self._session = session
        self._connection = connection
        self._outbox = outbox
        self._transcription = session.plugin(Transcription)
        self._requests = session.plugin(SpokenRequests)
        self._abandoned = asyncio.Event()

    @asynccontextmanager
    async def serve(self, feed: EventFeed) -> AsyncGenerator[None]:
        serving = asyncio.create_task(self._run(feed))
        try:
            yield
        finally:
            with suppress(TimeoutError):
                async with asyncio.timeout(_FINISH_TIMEOUT_SECONDS):
                    if not serving.done() and await self._connection.request_close():
                        await asyncio.shield(serving)
            if not serving.done():
                await self._connection.close()
                self._abandoned.set()
            await serving

    async def _run(self, feed: EventFeed) -> None:
        outcome: VoiceEnded | Exception = self._connection.local_end()
        try:
            try:
                outcome = await self._converse()
            finally:
                with suppress(SessionClosed):
                    await self._transcription.finish()
        except* Exception as failures:  # noqa: BLE001 -- VoiceStream.result() raises every failure.
            outcome = failures.exceptions[0] if len(failures.exceptions) == 1 else failures
            await self._connection.close()
        finally:
            self._connection.finish()
            feed.finish(outcome)

    async def _converse(self) -> VoiceEnded:
        async with asyncio.TaskGroup() as tasks:
            listening = tasks.create_task(self._listen())
            leaving = tasks.create_task(self._abandoned.wait())
            running = [
                listening,
                leaving,
                tasks.create_task(self._connection.deliver(self._outbox)),
                tasks.create_task(self._transcription.run()),
                tasks.create_task(self._requests.run(self._connection.submitted)),
            ]
            await asyncio.wait((listening, leaving), return_when=asyncio.FIRST_COMPLETED)
            for task in running:
                task.cancel()
        return self._connection.local_end() if listening.cancelled() else listening.result()

    async def _listen(self) -> VoiceEnded:
        async with aclosing(self._connection.events()) as events:
            async for event in events:
                match event:
                    case ReceivedSpeech():
                        self._requests.hear(event)
                        await self._transcription.hear(event.fragment)
                    case DelegationEvent() | VoiceDeliveryFailedEvent():
                        await self._session.emit(event)
                    case DelegationVideoDeltaEvent():
                        self._requests.video(event)
                    case VoiceEnded():
                        return event
        raise ProviderUnavailable("The connection to the voice conversation was lost")
