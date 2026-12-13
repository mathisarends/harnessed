import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager

import pytest

from harnessed import Agent, Approvals, Decision, Plugin, ReActLoop, hook, tool
from harnessed.errors import ConfigError, ProviderError
from harnessed.integrations.realtime import RealtimeLoop, SpeechStartedEvent
from harnessed.models import (
    AssistantMessage,
    ModelInfo,
    ModelRequest,
    ModelResponse,
    RealtimeListener,
    StopReason,
    ToolCall,
    ToolMessage,
    ToolStatus,
    UserMessage,
)
from harnessed.testing import ScriptedModel

_TIMEOUT_SECONDS = 5
_PCM = b"\x00\x01"


class Channel:
    def __init__(self, listener: RealtimeListener) -> None:
        self.listener = listener
        self.connected = False
        self.closed = False
        self.requests: list[ModelRequest] = []
        self.recording: list[bytes] = []
        self.played: list[int | None] = []
        self.replies: asyncio.Queue[ModelResponse] = asyncio.Queue()
        self.speaker: asyncio.Queue[bytes] = asyncio.Queue()
        self.resets = 0

    async def open(self, seed: ModelRequest) -> None:
        self.connected = True
        self.requests.append(seed)

    async def send_audio(self, chunk: bytes) -> None:
        assert self.connected
        self.recording.append(chunk)

    async def audio(self) -> AsyncIterator[bytes]:
        while True:
            yield await self.speaker.get()

    async def interrupt(self, *, played_ms: int | None = None) -> None:
        self.played.append(played_ms)

    async def reset(self) -> None:
        self.connected = False
        self.resets += 1

    async def respond(self, request: ModelRequest) -> ModelResponse:
        self.connected = True
        self.requests.append(request)
        return await self.replies.get()

    def answer(self, text: str) -> None:
        self.replies.put_nowait(ModelResponse(AssistantMessage(text)))

    def request_tool(self, name: str = "reserve") -> None:
        call = ToolCall(name, id="reservation")
        self.replies.put_nowait(ModelResponse(AssistantMessage(tool_calls=(call,))))


class Voice:
    info = ModelInfo("duplex")
    input_sample_rate = 16_000
    output_sample_rate = 24_000

    def __init__(self) -> None:
        self.channels: list[Channel] = []

    @asynccontextmanager
    async def connect(self, listener: RealtimeListener) -> AsyncGenerator[Channel, None]:
        channel = Channel(listener)
        self.channels.append(channel)
        try:
            yield channel
        finally:
            channel.closed = True


class Bookings(Plugin):
    def __init__(self, effects: list[str]) -> None:
        super().__init__()
        self.effects = effects

    @tool
    def reserve(self) -> str:
        self.effects.append("booked")
        return "ok"

    @hook(SpeechStartedEvent)
    def speaking(self, _event: SpeechStartedEvent) -> None:
        self.effects.append("speaking")


async def test_live_audio_remains_available_during_approval():
    pending = asyncio.Event()
    release = asyncio.Event()
    effects: list[str] = []

    async def approve(_request):
        pending.set()
        await release.wait()
        return Decision.ALLOW

    voice = Voice()
    agent = Agent(
        loop=RealtimeLoop(voice),
        approvals=Approvals(default=Decision.ASK, approver=approve),
        plugins=[Bookings(effects)],
    )
    async with asyncio.timeout(_TIMEOUT_SECONDS), agent.session() as session:
        live = session.plugin(RealtimeLoop)
        (channel,) = voice.channels
        channel.request_tool()
        handle = await session.submit("book")
        await pending.wait()
        await live.send_audio(_PCM)
        channel.speaker.put_nowait(_PCM)
        audio = live.audio()
        assert await anext(audio) == _PCM
        await channel.listener.speech_started()
        await live.interrupt(played_ms=30)
        assert not handle.done() and effects == ["speaking"]
        assert channel.recording == [_PCM] and channel.played == [30]
        channel.answer("reserved")
        release.set()
        result = await handle.result()
        assert result.text == "reserved" and effects == ["speaking", "booked"]
        assert result.tool_calls[0][1].status == ToolStatus.OK
        receipt = channel.requests[-1].messages[-1]
        assert isinstance(receipt, ToolMessage)
        assert receipt.tool_call_id == "reservation" and receipt.text == "ok"
    assert channel.closed


async def test_withdrawal_aborts_only_the_matching_turn_and_keeps_queued_input():
    pending = asyncio.Event()
    never = asyncio.Event()
    effects: list[str] = []

    async def wait_for_approval(_request):
        pending.set()
        await never.wait()
        return Decision.ALLOW

    voice = Voice()
    agent = Agent(
        loop=RealtimeLoop(voice),
        approvals=Approvals(default=Decision.ASK, approver=wait_for_approval),
        plugins=[Bookings(effects)],
    )
    async with asyncio.timeout(_TIMEOUT_SECONDS), agent.session() as session:
        (channel,) = voice.channels
        channel.request_tool()
        handle = await session.submit("book")
        await pending.wait()
        other = await session.submit("next")
        await channel.listener.cancelled(("not-this-call",))
        assert not handle.done()
        channel.answer("next answer")
        await channel.listener.cancelled(("reservation",))
        stopped = await handle.result()
        assert stopped.stop_reason == StopReason.ABORTED
        assert effects == [] and not session.approvals.pending
        assert channel.resets == 1
        completed = await other.result()
        assert completed.text == "next answer"


async def test_channel_is_bound_to_its_mount_and_transcripts_wake_the_owner():
    voice = Voice()
    agent = Agent(loop=RealtimeLoop(voice), instructions="Brief")
    async with (
        asyncio.timeout(_TIMEOUT_SECONDS),
        agent.session() as first,
        agent.session() as second,
    ):
        live = first.plugin(RealtimeLoop)
        assert not live.connected
        await live.send_audio(_PCM)
        assert (live.input_sample_rate, live.output_sample_rate) == (16_000, 24_000)
        channel, sibling = voice.channels
        assert channel.requests[0].messages[0].text == "Brief"
        channel.answer("hello")
        await channel.listener.heard(UserMessage("hi"))
        await first.wait_until_idle()
        assert [m.text for m in first.messages][-2:] == ["hi", "hello"]
        assert not sibling.connected and second.messages == ()
    assert channel.closed and sibling.closed


async def test_temporary_live_loop_leaves_the_default_model_untouched():
    voice = Voice()
    model = ScriptedModel(["ordinary"])
    async with asyncio.timeout(_TIMEOUT_SECONDS), Agent(model=model).session() as session:
        async with session.mount(RealtimeLoop(voice)):
            voice.channels[0].answer("spoken")
            live = await session.run("one")
            assert live.text == "spoken" and model.requests == []
        assert voice.channels[0].closed and session.plugin(ReActLoop)
        ordinary = await session.run("two")
        assert ordinary.text == "ordinary"
        assert model.requests[0].messages[-2].text == "spoken"


async def test_live_rejects_output_contracts_before_contacting_the_provider():
    voice = Voice()
    async with (
        asyncio.timeout(_TIMEOUT_SECONDS),
        Agent(loop=RealtimeLoop(voice)).session() as session,
    ):
        with pytest.raises(ConfigError, match="output"):
            await session.run("give me JSON", output=int)
        assert not voice.channels[0].requests


async def test_unknown_live_tool_never_reaches_a_registration():
    voice = Voice()
    async with (
        asyncio.timeout(_TIMEOUT_SECONDS),
        Agent(loop=RealtimeLoop(voice)).session() as session,
    ):
        voice.channels[0].request_tool("unknown")
        with pytest.raises(ProviderError, match="catalog"):
            await session.run("start")
        assert voice.channels[0].resets == 1
