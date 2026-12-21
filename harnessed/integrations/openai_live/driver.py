from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import aclosing, asynccontextmanager, suppress
from typing import TYPE_CHECKING

from harnessed.errors import ProviderUnavailable, SessionClosed

from .call import CallFeed
from .connection import CallEnded, CallEndReason, LiveConnection
from .events import DelegationEvent
from .line import VoiceLine
from .plugins import SpokenRequests, Transcription
from .transcript import SpeechFragment

if TYPE_CHECKING:
    from harnessed.runtime.session import Session

_CLOSE_TIMEOUT_SECONDS = 5.0


class CallDriver:
    def __init__(self, session: Session, connection: LiveConnection, *, line: VoiceLine) -> None:
        self._session = session
        self._connection = connection
        self._line = line
        self._transcription = session.plugin(Transcription)
        self._requests = session.plugin(SpokenRequests)
        self._abandoned = asyncio.Event()

    @asynccontextmanager
    async def serve(self, feed: CallFeed) -> AsyncGenerator[None]:
        serving = asyncio.create_task(self._run(feed))
        try:
            yield
        finally:
            if not serving.done() and await self._connection.request_close():
                await asyncio.wait((serving,), timeout=_CLOSE_TIMEOUT_SECONDS)
            if not serving.done():
                await self._connection.hang_up()
                self._abandoned.set()
            await serving

    async def _run(self, feed: CallFeed) -> None:
        outcome: CallEnded | Exception = self._closed()
        try:
            try:
                outcome = await self._converse()
            finally:
                with suppress(SessionClosed):
                    await self._transcription.finish()
        except* Exception as failures:  # noqa: BLE001 -- The caller of result() receives every failure.
            outcome = failures.exceptions[0] if len(failures.exceptions) == 1 else failures
            await self._connection.hang_up()
        finally:
            feed.finish(outcome)

    async def _converse(self) -> CallEnded:
        async with asyncio.TaskGroup() as tasks:
            listening = tasks.create_task(self._listen())
            leaving = tasks.create_task(self._abandoned.wait())
            running = [
                listening,
                leaving,
                tasks.create_task(self._connection.deliver(self._line)),
                tasks.create_task(self._transcription.run()),
                tasks.create_task(self._requests.run()),
            ]
            await asyncio.wait((listening, leaving), return_when=asyncio.FIRST_COMPLETED)
            for task in running:
                task.cancel()
        return self._closed() if listening.cancelled() else listening.result()

    async def _listen(self) -> CallEnded:
        async with aclosing(self._connection.events()) as events:
            async for event in events:
                match event:
                    case SpeechFragment():
                        await self._transcription.hear(event)
                    case DelegationEvent():
                        await self._session.emit(event)
                    case CallEnded():
                        return event
        raise ProviderUnavailable("The connection to the voice call was lost")

    def _closed(self) -> CallEnded:
        return CallEnded(CallEndReason.CLOSE_REQUESTED, self._connection.duration_seconds)
