"""Run PydanticAI's provider codecs offline, replacing only the network endpoints."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Self

import pytest

from harnessed import Agent, Plugin, Session, tool
from harnessed.events import Turn
from harnessed.integrations.realtime import RealtimeLoop
from harnessed.models import Role
from harnessed.testing import ScriptedModel, call

pytest.importorskip("pydantic_ai.realtime")
websockets = pytest.importorskip("websockets")

_TIMEOUT_SECONDS = 20.0


class LiveSocket:
    def __init__(self) -> None:
        self.incoming: asyncio.Queue[str] = asyncio.Queue()
        self.sent: list[str] = []
        self.typed: list[str] = []
        self.delegate = False

    @asynccontextmanager
    async def connect(self, url: str, **_kwargs: object) -> AsyncIterator[Self]:
        if "realtime" in url:
            self.emit("session.created", session={"model": "gpt-realtime-2.1"})
        yield self

    def emit(self, kind: str, **payload: object) -> None:
        self.incoming.put_nowait(json.dumps({"type": kind, "event_id": kind, **payload}))

    async def recv(self) -> str:
        return await self.incoming.get()

    async def __aiter__(self) -> AsyncIterator[str]:
        while True:
            yield await self.recv()

    async def send(self, raw: str) -> None:
        event = json.loads(raw)
        self.sent.append(event["type"])
        match event["type"]:
            case "session.start":
                self.emit("session.started", session={"model": "gpt-live-1"})
            case "session.update":
                self.emit("session.updated", session={"model": "gpt-realtime-2.1"})
            case "session.input_audio.append":
                self.emit("session.input_transcript.delta", start_ms=0, end_ms=150, delta="Hi")
                self.emit(
                    "session.delegation.created",
                    offset_ms=150,
                    delegation={"type": "delegation", "target": "responses", "id": "work"},
                )
                self.emit(
                    "response.event",
                    delegation_id="work",
                    event={
                        "type": "response.output_item.done",
                        "sequence_number": 1,
                        "output_index": 0,
                        "item": {
                            "type": "function_call",
                            "name": "ask_backend" if self.delegate else "lookup",
                            "call_id": "find",
                            "arguments": json.dumps(room_arguments(self.delegate)),
                        },
                    },
                )
                self.complete("asking")
            case "conversation.item.create":
                self.typed.append(event["item"]["content"][0]["text"])
            case "response.item.create" if event["item"]["type"] == "message":
                self.typed.append(event["item"]["content"][0]["text"])
            case "response.item.create":
                assert event["item"]["call_id"] == "find"
                assert "Room 12" in event["item"]["output"]
            case "response.create" if "session.start" in self.sent:
                if "event_id" in event:
                    self.emit(
                        "session.delegation.created",
                        client_event_id=event["event_id"],
                        offset_ms=150,
                        delegation={"type": "delegation", "target": "responses", "id": "work"},
                    )
                self.complete("answering")
                self.emit("session.output_transcript.delta", start_ms=200, end_ms=420, delta="Hey")
            case "response.create":
                response = {"id": "reply", **event.get("response", {})}
                self.emit("response.created", response={**response, "status": "in_progress"})
                self.emit(
                    "response.output_audio.delta",
                    response_id="reply",
                    item_id="message",
                    content_index=0,
                    output_index=0,
                    delta="AQI=",
                )
                self.emit(
                    "response.output_audio_transcript.done",
                    response_id="reply",
                    item_id="message",
                    content_index=0,
                    output_index=0,
                    transcript="Hello",
                )
                self.emit("response.done", response={**response, "status": "completed"})

    def complete(self, backend_id: str) -> None:
        self.emit(
            "response.event",
            delegation_id="work",
            event={
                "type": "response.completed",
                "sequence_number": 2,
                "response": {
                    "id": backend_id,
                    "created_at": 1,
                    "model": "gpt-5.6-sol",
                    "object": "response",
                    "output": [],
                    "parallel_tool_calls": True,
                    "tool_choice": "auto",
                    "tools": [],
                    "usage": {
                        "input_tokens": 10,
                        "output_tokens": 5,
                        "total_tokens": 15,
                        "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
                        "output_tokens_details": {"reasoning_tokens": 0},
                    },
                },
            },
        )


class Directory(Plugin):
    @tool(readonly=True)
    async def lookup(self) -> str:
        """Look up a room."""
        return "Room 12"


def room_arguments(delegate: bool) -> dict[str, str]:
    return {"task": "Find a room"} if delegate else {}


def venue_agent(name: str, *, delegate: bool) -> Agent:
    if delegate:
        worker = Agent(
            model=ScriptedModel([call(Directory.lookup), "Room 12"]), plugins=[Directory()]
        )
        return Agent(loop=RealtimeLoop(name, delegate_to=worker, mode="on_demand"))
    return Agent(loop=RealtimeLoop(name), plugins=[Directory()])


async def spoken_turn(session: Session) -> None:
    async for event in session.subscribe():
        if isinstance(event, Turn.EndedEvent):
            return


@pytest.mark.parametrize("delegate", [False, True])
async def test_openai_live_finalizes_a_spoken_turn_on_silence(
    monkeypatch: pytest.MonkeyPatch, delegate: bool
):
    pytest.importorskip("openai.types.live")
    socket = LiveSocket()
    monkeypatch.setenv("OPENAI_API_KEY", "offline")
    monkeypatch.setattr(websockets, "connect", socket.connect)
    socket.delegate = delegate
    agent = venue_agent("openai:gpt-live-1", delegate=delegate)
    async with asyncio.timeout(_TIMEOUT_SECONDS), agent.session() as session:
        live = session.plugin(RealtimeLoop)
        ended = asyncio.create_task(spoken_turn(session))
        await asyncio.sleep(0)
        await live.send_audio(bytes(960))
        await ended
        assert session.usage.input_tokens == 20
        assert bool(session.children) == delegate
        messages = [
            m.text for m in session.messages if m.role in (Role.USER, Role.ASSISTANT) and m.text
        ]
    assert messages == ["Hi", "Hey"]
    assert socket.sent == [
        "session.start",
        "session.input_audio.append",
        "response.item.create",
        "response.create",
    ]


@pytest.mark.parametrize("delegate", [False, True])
async def test_openai_realtime_answers_typed_input(monkeypatch: pytest.MonkeyPatch, delegate: bool):
    pytest.importorskip("openai")
    socket = LiveSocket()
    monkeypatch.setenv("OPENAI_API_KEY", "offline")
    monkeypatch.setattr(websockets, "connect", socket.connect)
    loop = RealtimeLoop("openai:gpt-realtime-2.1")
    if delegate:
        loop = RealtimeLoop(
            "openai:gpt-realtime-2.1", delegate_to=ScriptedModel(["Verified"]), mode="always"
        )
    agent = Agent(loop=loop)
    async with asyncio.timeout(_TIMEOUT_SECONDS), agent.session() as session:
        live = session.plugin(RealtimeLoop)
        chunks = live.audio()
        result = await session.run("Hi")
        assert await anext(chunks) == b"\x01\x02"
    assert result.text == "Hello"
    assert socket.typed == (["Verified"] if delegate else ["Hi"])
    assert socket.sent == ["session.update", "conversation.item.create", "response.create"]


class GeminiEndpoint:
    def __init__(self) -> None:
        self.incoming: asyncio.Queue[dict[str, object]] = asyncio.Queue()
        self.results: list[str] = []
        self.delegate = False
        self.speak_only = False
        self.typed: list[str] = []

    @asynccontextmanager
    async def connect(self, **_kwargs: object) -> AsyncIterator[Self]:
        yield self

    async def receive(self) -> AsyncIterator[object]:
        from google.genai.types import LiveServerMessage

        message = await self.incoming.get()
        yield LiveServerMessage.model_validate(message)

    async def send_client_content(self, **kwargs: object) -> None:
        self.typed.append(str(kwargs))
        if self.speak_only:
            self.answer()
            return
        self.incoming.put_nowait(
            {
                "toolCall": {
                    "functionCalls": [
                        {
                            "name": "ask_backend" if self.delegate else "lookup",
                            "args": room_arguments(self.delegate),
                            "id": "call",
                        }
                    ]
                }
            }
        )

    async def send_tool_response(self, *, function_responses: object) -> None:
        self.results.append(str(function_responses))
        self.answer()

    def answer(self) -> None:
        self.incoming.put_nowait(
            {"serverContent": {"outputTranscription": {"text": "Room 12"}, "turnComplete": True}}
        )


@pytest.mark.parametrize("delegate", [False, True])
async def test_gemini_live_gets_a_tool_result_before_turn_complete(
    monkeypatch: pytest.MonkeyPatch, delegate: bool
):
    live = pytest.importorskip("google.genai.live")
    endpoint = GeminiEndpoint()
    monkeypatch.setenv("GOOGLE_API_KEY", "offline")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(live.AsyncLive, "connect", endpoint.connect)
    endpoint.delegate = delegate
    agent = venue_agent("google:gemini-3.8-live", delegate=delegate)
    async with asyncio.timeout(_TIMEOUT_SECONDS), agent.session() as session:
        result = await session.run("Where is it?")
        assert bool(session.children) == delegate
    assert result.text == "Room 12"
    assert len(endpoint.results) == 1
    assert "Room 12" in endpoint.results[0]


async def test_gemini_speaks_the_backend_answer(monkeypatch: pytest.MonkeyPatch):
    live = pytest.importorskip("google.genai.live")
    endpoint = GeminiEndpoint()
    endpoint.speak_only = True
    monkeypatch.setenv("GOOGLE_API_KEY", "offline")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(live.AsyncLive, "connect", endpoint.connect)
    loop = RealtimeLoop(
        "google:gemini-3.8-live", delegate_to=ScriptedModel(["Verified"]), mode="always"
    )
    async with asyncio.timeout(_TIMEOUT_SECONDS), Agent(loop=loop).session() as session:
        result = await session.run("Where is it?")
        assert len(session.children) == 1
        assert result.text == "Room 12"
    assert endpoint.typed and "Verified" in endpoint.typed[0]
    assert "Where is it?" not in endpoint.typed[0]


async def test_gpt_live_speaks_the_backend_answer(monkeypatch: pytest.MonkeyPatch):
    pytest.importorskip("openai.types.live")
    socket = LiveSocket()
    monkeypatch.setenv("OPENAI_API_KEY", "offline")
    monkeypatch.setattr(websockets, "connect", socket.connect)
    loop = RealtimeLoop("openai:gpt-live-1", delegate_to=ScriptedModel(["Verified"]), mode="always")
    async with asyncio.timeout(_TIMEOUT_SECONDS), Agent(loop=loop).session() as session:
        result = await session.run("Where is it?")
        assert len(session.children) == 1
        assert result.text == "Hey"
    assert socket.typed == ["Verified"]


class RealtimeToolSocket(LiveSocket):
    async def send(self, raw: str) -> None:
        event = json.loads(raw)
        if event["type"] == "response.create" and "response.create" not in self.sent:
            self.sent.append("response.create")
            response = {"id": "ask", **event.get("response", {})}
            self.emit("response.created", response={**response, "status": "in_progress"})
            self.emit(
                "response.function_call_arguments.done",
                response_id="ask",
                call_id="find",
                name="ask_backend",
                item_id="function",
                output_index=0,
                arguments=json.dumps({"task": "Find a room"}),
            )
            self.emit("response.done", response={**response, "status": "completed"})
        elif event["type"] == "conversation.item.create" and "output" in event["item"]:
            assert event["item"]["call_id"] == "find"
            assert "Room 12" in event["item"]["output"]
            self.sent.append("conversation.item.create")
        else:
            await super().send(raw)


async def test_openai_realtime_can_request_a_backend_tool(monkeypatch: pytest.MonkeyPatch):
    pytest.importorskip("openai")
    socket = RealtimeToolSocket()
    monkeypatch.setenv("OPENAI_API_KEY", "offline")
    monkeypatch.setattr(websockets, "connect", socket.connect)
    agent = venue_agent("openai:gpt-realtime-2.1", delegate=True)
    async with asyncio.timeout(_TIMEOUT_SECONDS), agent.session() as session:
        result = await session.run("Where is it?")
        assert len(session.children) == 1
        assert result.text == "Hello"
    assert socket.sent.count("conversation.item.create") == 2
