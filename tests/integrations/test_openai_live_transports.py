import asyncio
from collections.abc import AsyncIterator

import pytest
from openai.types import live

from examples.applications._simulated_openai import SimulatedOpenAI, Simulation
from harnessed import Agent
from harnessed.errors import ConfigError, ProviderError, ProviderUnavailable, SessionClosed
from harnessed.integrations.openai_live import (
    LiveCommandError,
    LiveEvent,
    UnknownLiveEvent,
    VoiceAgent,
    VoiceEndReason,
)
from harnessed.testing import ScriptedModel

_DEADLINE_SECONDS = 20


@pytest.fixture
async def server() -> AsyncIterator[Simulation[SimulatedOpenAI]]:
    async with asyncio.timeout(_DEADLINE_SECONDS), SimulatedOpenAI.start() as running:
        yield running


class DelayedStart(SimulatedOpenAI):
    def __init__(self) -> None:
        super().__init__()
        self.allow_start = asyncio.Event()

    async def start_session(self) -> None:
        await self.send("session.future")
        await self.allow_start.wait()
        await super().start_session()


class RejectedStart(SimulatedOpenAI):
    async def start_session(self) -> None:
        await self.send(
            "error",
            error={
                "type": "invalid_request_error",
                "code": "invalid_model",
                "message": "Bad model",
            },
        )


async def test_only_a_real_started_event_releases_the_primary_stream():
    async with asyncio.timeout(_DEADLINE_SECONDS), DelayedStart.start() as (openai, client):
        voice = VoiceAgent(Agent(model=ScriptedModel([])), client=client)
        observed = asyncio.Event()
        entered = asyncio.Event()
        events: list[LiveEvent] = []
        audio: list[bytes] = []

        def observe(event: LiveEvent) -> None:
            events.append(event)
            observed.set()

        async def caller() -> None:
            async with voice.websocket(on_audio=audio.append, on_event=observe) as stream:
                entered.set()
                assert stream.started is events[1]
                assert stream.live.session_id == "live_primary"
                await stream.live.input_audio.append(b"\x11\x22")

        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(caller())
            await observed.wait()
            assert isinstance(events[0], UnknownLiveEvent)
            assert not entered.is_set()
            initial = await openai.commands.get()
            assert initial["type"] == "session.start"
            assert openai.commands.empty()
            openai.allow_start.set()
        assert openai.paths == ["/v1/live/sessions"]
        assert initial["session"]["audio"] == {
            "format": {"type": "audio/pcm", "rate": 24000},
            "output": {"voice": "marin"},
        }
        assert initial["session"]["delegation"] == {"type": "client"}
        assert "client" not in initial["session"]
        chunk = await openai.commands.get()
        assert chunk == {"type": "session.input_audio.append", "audio": "ESI="}
        close = await openai.commands.get()
        assert close["type"] == "session.close"
        assert openai.closed_over_http == []


async def test_primary_audio_controls_and_delegations_use_the_same_connection(server):
    openai, client = server
    voice = VoiceAgent(Agent(model=ScriptedModel(["Thursday."])), client=client)
    audio: list[bytes] = []
    observed: list[LiveEvent] = []
    async with voice.websocket(
        audio_format={"type": "audio/pcm", "rate": 16000},
        on_audio=audio.append,
        on_event=observed.append,
    ) as stream:
        assert openai.session["audio"]["format"]["rate"] == 16000
        assert isinstance(stream.started, live.SessionStartedEvent)
        await openai.commands.get()
        await openai.send("session.output_audio.delta", delta="AAE=")
        await openai.send("session.output_audio.delta", delta="AgM=")
        await stream.live.input_audio.append(b"\x00\x01")
        chunk = await openai.commands.get()
        assert chunk["audio"] == "AAE="
        mute = await stream.live.input_audio.mute()
        muted = await openai.commands.get()
        await openai.send("session.input_audio.muted", client_event_id=muted["event_id"])
        await mute.wait(timeout_seconds=_DEADLINE_SECONDS)
        assert audio == [b"\x00\x01", b"\x02\x03"]
        await stream.live.send({"type": "decision.create", "event_id": "d"})
        decision = await openai.commands.get()
        assert decision == {"type": "decision.create", "event_id": "d"}
        await openai.user("What day")
        delegation = await openai.delegate()
        answer = await openai.commands.get()
        assert answer["content"] == "Thursday."
        assert answer["delegation_id"] == delegation
        await openai.end()
        result = await stream.result()
        assert result.closed is observed[-1]
        assert result.transcript[0].text == "What day"
    assert openai.paths == ["/v1/live/sessions"]
    assert openai.closed_over_http == []


@pytest.mark.parametrize("encoding", ["audio/pcma", "audio/pcmu"])
async def test_g711_allows_single_byte_samples(server, encoding):
    openai, client = server
    audio: list[bytes] = []
    voice = VoiceAgent(Agent(model=ScriptedModel([])), client=client)
    async with voice.websocket(
        audio_format={"type": encoding, "rate": 8000}, on_audio=audio.append
    ) as stream:
        await openai.commands.get()
        await stream.live.input_audio.append(b"\xff")
        chunk = await openai.commands.get()
        assert chunk["audio"] == "/w=="
        assert openai.session["audio"]["format"] == {"type": encoding, "rate": 8000}


@pytest.mark.parametrize(
    "audio_format",
    [
        pytest.param({"type": "audio/pcmu", "rate": 24000}, id="g711-rate"),
        pytest.param({"type": "audio/pcm", "rate": 44100}, id="pcm-rate"),
        pytest.param({"type": "audio/mp3", "rate": 8000}, id="unknown-codec"),
    ],
)
async def test_unsupported_formats_fail_before_connect(server, audio_format):
    openai, client = server
    audio: list[bytes] = []
    voice = VoiceAgent(Agent(model=ScriptedModel([])), client=client)
    with pytest.raises(ConfigError):
        async with voice.websocket(on_audio=audio.append, audio_format=audio_format):
            pytest.fail("Unexpected connection")
    assert openai.paths == []


async def test_browser_settings_do_not_leak_into_the_primary_request(server):
    openai, client = server
    audio: list[bytes] = []
    voice = VoiceAgent(
        Agent(model=ScriptedModel([])), client=client, provider_options={"idle_timeout_s": 30}
    )
    with pytest.raises(ConfigError, match="idle_timeout_s"):
        async with voice.websocket(on_audio=audio.append):
            pytest.fail("Unexpected connection")
    assert openai.paths == []


async def test_invalid_audio_and_sip_commands_are_not_sent_on_primary(server):
    openai, client = server
    audio: list[bytes] = []
    voice = VoiceAgent(Agent(model=ScriptedModel([])), client=client)
    async with voice.websocket(on_audio=audio.append) as stream:
        await openai.commands.get()
        with pytest.raises(ConfigError, match="empty"):
            await stream.live.input_audio.append(b"")
        with pytest.raises(ConfigError, match="two-byte"):
            await stream.live.input_audio.append(b"\x00")
        with pytest.raises(ConfigError, match="SIP"):
            await stream.live.send({"type": "transport.dtmf.send", "event": "1"})
        assert openai.commands.empty()
        await openai.send("session.output_audio.delta", delta="%%%")
        with pytest.raises(ProviderError, match="base64"):
            await stream.result()
        assert audio == []


async def test_startup_error_is_raised_on_context_entry_and_socket_is_released():
    async with asyncio.timeout(_DEADLINE_SECONDS), RejectedStart.start() as (openai, client):
        voice = VoiceAgent(Agent(model=ScriptedModel([])), client=client)
        audio: list[bytes] = []
        with pytest.raises(LiveCommandError, match="Bad model") as failure:
            async with voice.websocket(on_audio=audio.append):
                pytest.fail("A rejected session must not yield a stream")
        assert failure.value.event.error.code == "invalid_model"
        assert openai.connection is not None
        await openai.connection.wait_closed()
        assert openai.closed_over_http == []


async def test_lost_primary_is_terminal_and_does_not_repeat_the_session(server):
    openai, client = server
    voice = VoiceAgent(Agent(model=ScriptedModel([])), client=client)
    audio: list[bytes] = []
    async with voice.websocket(on_audio=audio.append) as stream:
        pending = await stream.live.instructions.append("Be brief.")
        assert openai.connection is not None
        await openai.connection.close(code=1011)
        with pytest.raises(ProviderUnavailable, match="primary"):
            await stream.result()
        with pytest.raises(SessionClosed):
            await pending.wait(timeout_seconds=_DEADLINE_SECONDS)
    assert openai.paths == ["/v1/live/sessions"]
    assert openai.closed_over_http == []


async def test_borrowed_sideband_detaches_without_start_close_or_hangup(server):
    openai, client = server
    voice = VoiceAgent(Agent(model=ScriptedModel(["Three."])), client=client)
    async with voice.attach("live_existing") as stream:
        assert stream.live.session_id == "live_existing"
        assert openai.paths == ["/v1/live/sessions/live_existing/attach"]
        assert openai.commands.empty()
        assert openai.session == {}
        await openai.send("session.usage.updated", usage={"seconds": 9})
        await openai.user("One plus two")
        await openai.delegate()
        answer = await openai.spoken()
        assert answer == "Three."
    result = await stream.result()
    assert result.reason is VoiceEndReason.DETACHED
    assert result.duration_seconds == 9
    assert result.closed is None
    assert openai.commands.empty()
    assert openai.closed_over_http == []
    assert openai.connection is not None
    await openai.connection.wait_closed()


async def test_explicit_close_on_a_borrowed_session_reaches_the_provider(server):
    openai, client = server
    voice = VoiceAgent(Agent(model=ScriptedModel([])), client=client)
    async with voice.attach("sip_session") as stream:
        await stream.live.send({"type": "transport.dtmf.send", "event": "1"})
        key = await openai.commands.get()
        assert key == {"type": "transport.dtmf.send", "event": "1"}
        closed = await stream.live.close()
        result = await stream.result()
        assert closed is result.closed
        assert result.reason is VoiceEndReason.CLOSE_REQUESTED
    close = await openai.commands.get()
    assert close["type"] == "session.close"
    assert openai.commands.empty()
    assert openai.closed_over_http == []


async def test_explicit_close_before_context_exit_does_not_hang_up_again(server):
    openai, client = server
    voice = VoiceAgent(Agent(model=ScriptedModel([])), client=client)
    async with voice.stream("offer") as stream:
        closed = await stream.live.close()
    result = await stream.result()
    assert result.closed is closed
    assert openai.closed_over_http == []


async def test_an_observer_failure_never_hangs_up_a_borrowed_call(server):
    openai, client = server
    voice = VoiceAgent(Agent(model=ScriptedModel([])), client=client)

    def observe(event: LiveEvent) -> None:
        raise ValueError(event.type)

    async with voice.attach("borrowed", on_event=observe) as stream:
        await openai.send("session.paused")
        with pytest.raises(ValueError, match="paused"):
            await stream.result()
    assert openai.closed_over_http == []
    assert openai.commands.empty()
