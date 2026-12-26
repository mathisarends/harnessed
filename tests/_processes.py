import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

_WATCHDOG_SECONDS = 5


class WatchedProcess:
    def __init__(
        self,
        port: int,
        connection: asyncio.Future[tuple[asyncio.StreamReader, asyncio.StreamWriter]],
    ) -> None:
        self.source = (
            "import socket, time\n"
            f"connection = socket.create_connection(('127.0.0.1', {port}))\n"
            "open('started', 'w').close()\n"
            "time.sleep(60)\n"
        )
        self._connection = connection

    async def started(self) -> None:
        await asyncio.wait_for(asyncio.shield(self._connection), _WATCHDOG_SECONDS)

    async def ended(self) -> bool:
        reader, _ = self._connection.result()
        try:
            async with asyncio.timeout(_WATCHDOG_SECONDS):
                with suppress(ConnectionResetError):
                    await reader.read()
        except TimeoutError:
            return False
        return True


@asynccontextmanager
async def watched_process() -> AsyncIterator[WatchedProcess]:
    connection = asyncio.get_running_loop().create_future()

    def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        connection.set_result((reader, writer))

    server = await asyncio.start_server(accept, "127.0.0.1", 0)
    try:
        yield WatchedProcess(server.sockets[0].getsockname()[1], connection)
    finally:
        server.close()
        if connection.done():
            _, writer = connection.result()
            writer.close()
