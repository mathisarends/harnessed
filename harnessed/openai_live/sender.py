from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from contextlib import asynccontextmanager, contextmanager, suppress
from typing import TYPE_CHECKING

from harnessed.errors import ProviderUnavailable, SessionClosed

from .errors import LiveCommandError
from .events import VoiceDeliveryFailedEvent
from .outbox import Reply, ReplyChannel
from .receipts import LiveReceipt, Receipts

if TYPE_CHECKING:
    from openai.types.live import ErrorEvent, SessionUsage

    from .native import LiveSocket, SessionResource

try:
    from openai.types.live import CommentaryAppendedEvent, SessionClosedEvent, ThinkingAppendedEvent
    from websockets.exceptions import ConnectionClosed
except ModuleNotFoundError as error:
    if error.name not in ("openai", "websockets"):
        raise


class LiveSender:
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self._receipts = Receipts()
        self.usage: SessionUsage | None = None
        self._socket: LiveSocket | None = None
        self._ready = asyncio.Event()
        self._writing = asyncio.Lock()
        self._closing: LiveReceipt[SessionClosedEvent] | None = None
        self._finished = False

    @property
    def attached(self) -> bool:
        return self._socket is not None

    async def wait_ready(self) -> None:
        await self._ready.wait()

    @contextmanager
    def bind(self, socket: LiveSocket) -> Generator[None]:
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
        issue: Callable[[SessionResource, str], Awaitable[None]],
    ) -> LiveReceipt[Ack]:
        async with self.write() as socket:
            receipt = self._receipts.expect(confirmation)
            await issue(socket.session, receipt.event_id)
            return receipt

    async def deliver(self, reply: Reply) -> None:
        async with self.write(wait_for_close=True) as socket:
            if reply.channel is ReplyChannel.SPOKEN:
                channel = socket.session.commentary
                confirmation = CommentaryAppendedEvent
            else:
                channel = socket.session.thinking
                confirmation = ThinkingAppendedEvent
            receipt = self._receipts.expect(confirmation, reply=reply)
            await channel.append(
                content=reply.text, delegation_id=reply.delegation_id, event_id=receipt.event_id
            )

    def confirm(self, client_event_id: str | None, event: object) -> None:
        self._receipts.accept(client_event_id, event)

    def reject(self, event: ErrorEvent) -> VoiceDeliveryFailedEvent | None:
        rejected = event.error.client_event_id
        if rejected is None:
            rejected = event.client_event_id
        failure = self._receipts.reject(rejected, event)
        if self._closing is not None and self._closing.event_id == rejected:
            self._closing = None
        return failure

    @asynccontextmanager
    async def write(self, *, wait_for_close: bool = False) -> AsyncGenerator[LiveSocket]:
        while True:
            async with self._writing:
                socket = await self._connected()
                closing = self._closing
                if closing is None:
                    try:
                        yield socket
                    except (ConnectionClosed, OSError) as error:
                        raise ProviderUnavailable(
                            "The connection dropped during a Live command"
                        ) from error
                    return
                if not wait_for_close:
                    raise SessionClosed("The voice conversation is closing")
            with suppress(LiveCommandError):
                await closing.wait(timeout_seconds=None)

    async def request_close(self) -> LiveReceipt[SessionClosedEvent]:
        async with self._writing:
            if self._closing is not None:
                return self._closing
            socket = await self._connected()
            receipt = self._receipts.expect(SessionClosedEvent)
            self._closing = receipt
            try:
                await socket.session.close(event_id=receipt.event_id)
            except asyncio.CancelledError:
                self._closing = None
                raise
            except (ConnectionClosed, OSError) as error:
                self._closing = None
                raise ProviderUnavailable("The connection dropped while closing Live") from error
            return receipt

    def finish(self, closed: SessionClosedEvent | None = None) -> None:
        self._finished = True
        self._ready.set()
        if closed is not None and self._closing is not None:
            self._receipts.accept(self._closing.event_id, closed)
        self._receipts.finish()

    async def _connected(self) -> LiveSocket:
        while not self._finished:
            await self.wait_ready()
            if self._socket is not None and not self._finished:
                return self._socket
        raise SessionClosed("The voice conversation has ended")
