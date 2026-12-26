"""Answer the OpenAI Live API on localhost, so a voice agent runs without audio or network."""

import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from itertools import count
from typing import Any, NamedTuple, Self

import httpx2
from openai import AsyncOpenAI, DefaultAsyncHttpxClient
from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

_WORD_DURATION_MS = 250
_TURN_PAUSE_MS = 500


class Simulation[S](NamedTuple):
    openai: S
    client: AsyncOpenAI


class SimulatedOpenAI:
    def __init__(self) -> None:
        self.session: dict[str, Any] = {}
        self.commands: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.paths: list[str] = []
        self.closed_over_http: list[str] = []
        self.time_ms = 0
        self.connection: ServerConnection | None = None
        self.connected = asyncio.Event()
        self._ids = count(1)

    @classmethod
    @asynccontextmanager
    async def start(cls) -> AsyncGenerator[Simulation[Self]]:
        openai = cls()
        transport = httpx2.MockTransport(openai.respond)
        async with serve(openai.attach, "127.0.0.1", 0) as server:
            port = next(iter(server.sockets)).getsockname()[1]
            async with AsyncOpenAI(
                api_key="simulated",
                websocket_base_url=f"ws://127.0.0.1:{port}/v1",
                http_client=DefaultAsyncHttpxClient(transport=transport),
                max_retries=0,
            ) as client:
                yield Simulation(openai, client)

    async def user(self, text: str) -> None:
        await self._speak("session.input_transcript.delta", text)

    async def voice(self, text: str) -> None:
        await self._speak("session.output_transcript.delta", text)

    async def delegate(self, *, video_frame_count: int = 0) -> str:
        delegation_id = f"delegation_{next(self._ids)}"
        delegation: dict[str, object] = {
            "id": delegation_id,
            "type": "delegation",
            "target": "client",
        }
        if video_frame_count:
            delegation["video_frame_count"] = video_frame_count
        await self.send("session.delegation.created", delegation=delegation, offset_ms=self.time_ms)
        return delegation_id

    async def video(
        self,
        delegation_id: str,
        delta: str,
        *,
        frame_index: int = 0,
        chunk_index: int = 0,
        chunk_count: int = 1,
        mime_type: str = "image/png",
    ) -> None:
        await self.send(
            "session.delegation.video.delta",
            delegation_id=delegation_id,
            frame_index=frame_index,
            chunk_index=chunk_index,
            chunk_count=chunk_count,
            offset_ms=self.time_ms,
            mime_type=mime_type,
            delta=delta,
        )

    async def spoken(self) -> str:
        while True:
            command = await self.commands.get()
            if command["type"] == "session.commentary.append":
                return command["content"]

    async def end(self, reason: str = "remote_hangup") -> None:
        usage = {"seconds": self.time_ms / 1_000}
        await self.send("session.closed", reason=reason, usage=usage, session={})

    async def send(self, kind: str, **fields: object) -> None:
        event = {"type": kind, "event_id": f"event_{next(self._ids)}", **fields}
        await self.transmit(json.dumps(event))

    async def transmit(self, message: str) -> None:
        await self.connected.wait()
        assert self.connection is not None
        await self.connection.send(message)

    def respond(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/hangup"):
            self.closed_over_http.append(request.url.path)
            return httpx2.Response(200)
        created = json.loads(request.content)
        self.session = created["session"]
        transport = {"type": "webrtc", "sdp": f"answer to {created['transport']['sdp']}"}
        return httpx2.Response(200, json={"session": {"id": "live_1"}, "transport": transport})

    async def attach(self, connection: ServerConnection) -> None:
        assert connection.request is not None
        self.paths.append(connection.request.path)
        self.connection = connection
        self.connected.set()
        try:
            async for message in connection:
                command = json.loads(message)
                self.commands.put_nowait(command)
                if command["type"] == "session.start":
                    self.session = command["session"]
                    await self.start_session()
                elif command["type"] == "session.close":
                    await self.end("close_requested")
        except ConnectionClosed:
            pass

    async def start_session(self) -> None:
        await self.send("session.started", session={"id": "live_primary", **self.session})

    async def _speak(self, kind: str, text: str) -> None:
        self.time_ms += _TURN_PAUSE_MS
        for word in text.split():
            start_ms = self.time_ms
            self.time_ms += _WORD_DURATION_MS
            await self.send(kind, delta=f" {word}", start_ms=start_ms, end_ms=self.time_ms)
