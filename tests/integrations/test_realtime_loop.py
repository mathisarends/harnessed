import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace

import pytest

from harnessed import Agent, Approvals, Decision, Plugin, ReActLoop, hook, tool
from harnessed.errors import ConfigError, ProviderError
from harnessed.events import SubagentStatus
from harnessed.hooks import ReviewToolResult
from harnessed.integrations.realtime import DelegationMode, RealtimeLoop, SpeechStartedEvent
from harnessed.models import (
    AssistantMessage,
    ModelChunk,
    ModelInfo,
    ModelRequest,
    ModelResponse,
    ModelUsage,
    RealtimeListener,
    StopReason,
    ToolCall,
    ToolMessage,
    ToolStatus,
    UserMessage,
)
from harnessed.testing import CallbackModel, ScriptedModel, call, reply
from tests._commits import CommitRecorder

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
        self.responding = asyncio.Event()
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
        self.responding.set()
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


async def test_always_delegates_to_an_agent_with_private_tools_and_conversation_history():
    voice = Voice()
    effects: list[str] = []
    worker = ScriptedModel(
        [call(Bookings.reserve), reply("Reserved", usage=ModelUsage(8, 3)), "Yes"]
    )
    backend = Agent(model=worker, instructions="Internal policy", plugins=[Bookings(effects)])
    loop = RealtimeLoop(voice, delegate_to=backend, mode="always")
    async with asyncio.timeout(_TIMEOUT_SECONDS), Agent(loop=loop).session() as session:
        (channel,) = voice.channels
        channel.answer("Reserved!")
        channel.answer("Yes.")
        first = await session.run("Book a table")
        second = await session.run("Did that work?")
        assert first.text == "Reserved!" and second.text == "Yes."
        assert len(session.children) == 2
        assert session.tree_usage.input_tokens == 8
        assert session.usage.input_tokens == 0
    assert effects == ["booked"]
    worker_tools = {t.name for t in worker.requests[0].tools}
    assert "reserve" in worker_tools and "ask_backend" not in worker_tools
    assert "Book a table" in [m.text for m in worker.requests[-1].messages]
    assert "Did that work?" in [m.text for m in worker.requests[-1].messages]
    assert [r.messages[-1].text for r in channel.requests] == ["Reserved", "Yes"]
    assert all(not r.tools for r in channel.requests)
    assert "Internal policy" not in repr(channel.requests)


async def test_on_demand_voice_can_answer_alone_or_delegate_only_the_requested_task():
    voice = Voice()
    backend = ScriptedModel(["Tuesday"])
    loop = RealtimeLoop(voice, delegate_to=backend, mode=DelegationMode.ON_DEMAND)
    async with asyncio.timeout(_TIMEOUT_SECONDS), Agent(loop=loop).session() as session:
        (channel,) = voice.channels
        channel.answer("Hello")
        await session.run("Private greeting")
        assert not backend.requests
        channel.replies.put_nowait(call("ask_backend", task="Check availability"))
        channel.answer("Tuesday works")
        result = await session.run("When can we meet?")
        assert result.text == "Tuesday works"
        assert len(session.children) == 1
    assert "ask_backend" in {t.name for t in channel.requests[0].tools}
    assert [m.text for m in backend.requests[0].messages] == ["Check availability"]
    receipt = channel.requests[-1].messages[-1]
    assert isinstance(receipt, ToolMessage)
    assert receipt.text == "Tuesday"


async def test_always_respects_parent_approval_before_starting_a_backend():
    voice = Voice()
    backend = ScriptedModel([])
    agent = Agent(
        loop=RealtimeLoop(voice, delegate_to=backend, mode="always"),
        approvals=Approvals(deny=[RealtimeLoop.ask_backend]),
    )
    async with asyncio.timeout(_TIMEOUT_SECONDS), agent.session() as session:
        channel = voice.channels[0]
        channel.answer("Unable to help")
        await session.run("private question")
        assert not session.children
    assert not backend.requests
    assert len(channel.requests) == 1
    assert "private question" not in repr(channel.requests)


async def test_always_refuses_unexpected_voice_tools_after_delegation():
    voice = Voice()
    effects: list[str] = []
    agent = Agent(
        loop=RealtimeLoop(voice, delegate_to=ScriptedModel(["No action"]), mode="always"),
        plugins=[Bookings(effects)],
    )
    async with asyncio.timeout(_TIMEOUT_SECONDS), agent.session() as session:
        channel = voice.channels[0]
        channel.request_tool()
        with pytest.raises(ProviderError, match="catalog"):
            await session.run("Question")
        assert channel.resets == 1
    assert not effects


def test_realtime_delegation_needs_an_explicit_target_and_mode():
    voice = Voice()
    with pytest.raises(ConfigError, match="delegate_to"):
        RealtimeLoop(voice, mode="always")
    with pytest.raises(ConfigError, match="mode"):
        RealtimeLoop(voice, delegate_to=ScriptedModel([]))
    with pytest.raises(ConfigError, match="mode"):
        RealtimeLoop(voice, delegate_to=ScriptedModel([]), mode="sometimes")


async def test_realtime_cancellation_drains_the_running_backend():
    started = asyncio.Event()
    release = asyncio.Event()
    stopped = asyncio.Event()

    async def block(_request: ModelRequest) -> AsyncIterator[ModelChunk]:
        try:
            started.set()
            await release.wait()
            yield ModelChunk(text="Too late")
        finally:
            stopped.set()

    voice = Voice()
    loop = RealtimeLoop(voice, delegate_to=CallbackModel(block), mode="always")
    async with asyncio.timeout(_TIMEOUT_SECONDS), Agent(loop=loop).session() as session:
        handle = await session.submit("start")
        await started.wait()
        await handle.cancel()
        result = await handle.result()
        assert result.stop_reason == StopReason.ABORTED
        assert stopped.is_set()
        assert session.children[0].status == SubagentStatus.CANCELLED
        assert not voice.channels[0].requests


async def test_resuming_before_speech_reuses_the_reviewed_backend_result():
    entered = asyncio.Event()
    release = asyncio.Event()

    async def backend(_request: ModelRequest) -> AsyncIterator[ModelChunk]:
        entered.set()
        await release.wait()
        yield ModelChunk(text="Confidential booking details")

    class Review(Plugin):
        @hook(ReviewToolResult)
        async def review(self, _event, next_):
            result = await next_()
            return replace(result, content="Booking confirmed")

    voice = Voice()
    loop = RealtimeLoop(voice, delegate_to=CallbackModel(backend), mode="always")
    agent = Agent(loop=loop, plugins=[Review()])
    store = CommitRecorder(documents=True)
    async with asyncio.timeout(_TIMEOUT_SECONDS):
        async with agent.session(id="booking", store=store) as session:
            await session.submit("Book a table")
            await entered.wait()
            pause = asyncio.create_task(session.pause())
            await asyncio.sleep(0)
            release.set()
            await pause
            assert not voice.channels[0].requests
            assert len(session.children) == 1
        async with agent.session(state=store.latest("booking")) as restored:
            speaker = voice.channels[-1]
            speaker.answer("Confirmed.")
            await restored.resume()
            await restored.wait_until_idle()
            assert len(restored.children) == 1
            assert restored.messages[-1].text == "Confirmed."
            assert speaker.requests[0].messages[-1].text == "Booking confirmed"
            assert "Confidential" not in repr(speaker.requests)


def test_named_backend_is_visible_in_the_loop_description(monkeypatch: pytest.MonkeyPatch):
    pytest.importorskip("openai")
    monkeypatch.setenv("OPENAI_API_KEY", "offline")
    loop = RealtimeLoop(Voice(), delegate_to="openai-responses:gpt-5.4", mode="always")
    description = Agent(loop=loop).describe()
    assert description.model is None
    assert "gpt-5.4" in description.loop and "mode='always'" in description.loop


async def test_resume_after_a_committed_voice_answer_does_not_repeat_the_request():
    voice = Voice()
    worker = ScriptedModel(["Booked"])
    agent = Agent(loop=RealtimeLoop(voice, delegate_to=worker, mode="always"))
    store = CommitRecorder(documents=True)
    async with asyncio.timeout(_TIMEOUT_SECONDS):
        async with agent.session(id="spoken", store=store) as session:
            await session.submit("Book now")
            speaker = voice.channels[0]
            await speaker.responding.wait()
            pause = asyncio.create_task(session.pause())
            await asyncio.sleep(0)
            speaker.answer("Booked.")
            await pause
        async with agent.session(state=store.latest("spoken")) as restored:
            await restored.resume()
            await restored.wait_until_idle()
            assert restored.messages[-1].text == "Booked."
            assert not voice.channels[-1].requests
            assert len(worker.requests) == 1
