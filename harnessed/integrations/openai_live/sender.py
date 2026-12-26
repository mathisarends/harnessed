from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from contextlib import asynccontextmanager, contextmanager
from typing import TYPE_CHECKING

from harnessed.errors import ProviderUnavailable, SessionClosed

from .receipts import LiveReceipt, Receipts

if TYPE_CHECKING:
    from openai.resources.live.sideband import AsyncSidebandConnection, AsyncSidebandSessionResource
    from openai.types.live import ErrorEvent, SessionUsage

try:
    from openai.types.live import SessionClosedEvent
    from websockets.exceptions import ConnectionClosed
except ModuleNotFoundError as error:
    if error.name not in ("openai", "websockets"):
        raise


class LiveSender:
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self._receipts = Receipts()
        self.usage: SessionUsage | None = None
        self._socket: AsyncSidebandConnection | None = None
        self._ready = asyncio.Event()
        self._writing = asyncio.Lock()
        self._closing: LiveReceipt[SessionClosedEvent] | None = None
        self._finished = False

    @property
    def attached(self) -> bool:
        return self._socket is not None

    @contextmanager
    def bind(self, socket: AsyncSidebandConnection) -> Generator[None]:
        self._socket = socket
        self._ready.set()
        try:
            yield
        finally:
            self._socket = None
            if not self._finished:
                self._ready.clear()

    async def command[Ack](
        self,
        confirmation: type[Ack],
        issue: Callable[[AsyncSidebandSessionResource, str], Awaitable[None]],
    ) -> LiveReceipt[Ack]:
        async with self.write() as socket:
            receipt = self._receipts.expect(confirmation)
            await issue(socket.session, receipt.event_id)
            return receipt

    def confirm(self, client_event_id: str | None, event: object) -> None:
        self._receipts.accept(client_event_id, event)

    def reject(self, event: ErrorEvent) -> None:
        rejected = self._receipts.reject(event)
        if self._closing is not None and self._closing.event_id == rejected:
            self._closing = None

    @asynccontextmanager
    async def write(self) -> AsyncGenerator[AsyncSidebandConnection]:
        async with self._writing:
            socket = await self._connected()
            if self._closing is not None:
                raise SessionClosed("The voice conversation is closing")
            try:
                yield socket
            except (ConnectionClosed, OSError) as error:
                raise ProviderUnavailable("The connection dropped during a Live command") from error

    async def request_close(self) -> LiveReceipt[SessionClosedEvent]:
        async with self._writing:
            if self._closing is not None:
                return self._closing
            socket = await self._connected()
            receipt = self._receipts.expect(SessionClosedEvent)
            self._closing = receipt
            try:
                await socket.session.close(event_id=receipt.event_id)
            except (ConnectionClosed, OSError) as error:
                raise ProviderUnavailable("The connection dropped while closing Live") from error
            return receipt

    def finish(self, closed: SessionClosedEvent | None = None) -> None:
        self._finished = True
        self._ready.set()
        if closed is not None and self._closing is not None:
            self._receipts.accept(self._closing.event_id, closed)
        self._receipts.finish()

    async def _connected(self) -> AsyncSidebandConnection:
        while not self._finished:
            await self._ready.wait()
            if self._socket is not None and not self._finished:
                return self._socket
        raise SessionClosed("The voice conversation has ended")
