import asyncio
import json
from collections.abc import AsyncIterator
from typing import override

import pytest
from openai.types import live

from examples.applications._simulated_openai import SimulatedOpenAI, Simulation
from harnessed import Agent, Plugin, hook
from harnessed.errors import ConfigError, ProviderError, SessionClosed
from harnessed.events import SessionStatus, SessionStatusChangedEvent
from harnessed.integrations.openai_live import (
    LiveCommandError,
    LiveEvent,
    ReplyChannel,
    UnknownLiveEvent,
    VoiceAgent,
    VoiceDeliveryFailedEvent,
    VoiceEndReason,
    VoiceOptions,
)
from harnessed.models import ModelChunk, TextPartRef, TextPurpose
from harnessed.testing import ScriptedModel

_DEADLINE_SECONDS = 20
_ACK_SECONDS = 3


class DeferredClose(SimulatedOpenAI):
    @override
    async def end(self, reason: str = "remote_hangup") -> None:
        if reason != "close_requested":
            await super().end(reason)


@pytest.fixture
async def server() -> AsyncIterator[Simulation[SimulatedOpenAI]]:
    async with asyncio.timeout(_DEADLINE_SECONDS), SimulatedOpenAI.start() as running:
        yield running


async def test_channels_correlate_out_of_order_confirmations_by_id_and_type(server):
    openai, client = server
    voice = VoiceAgent(Agent(model=ScriptedModel([])), client=client)
    async with voice.stream("offer") as stream:
        assert stream.live.session_id == "live_1"
        guidance = await stream.live.instructions.append("Use formal address.")
        context = await stream.live.thinking.append("The shop opens at nine.", delegation_id="a")
        speech = await stream.live.commentary.append("We're open.", delegation_id="b")
        commands = [await openai.commands.get() for _ in range(3)]
        assert [command["type"] for command in commands] == [
            "session.instructions.append",
            "session.thinking.append",
            "session.commentary.append",
        ]
        assert [command["event_id"] for command in commands] == [
            guidance.event_id,
            context.event_id,
            speech.event_id,
        ]
        assert [command.get("delegation_id") for command in commands] == [None, "a", "b"]
        assert commands[0]["content"] == "Use formal address."
        await openai.send("session.input_audio.muted", client_event_id=guidance.event_id)
        await openai.send(
            "session.commentary.appended", client_event_id=speech.event_id, start_ms=1, end_ms=2
        )
        spoken = await speech.wait(timeout_seconds=_ACK_SECONDS)
        assert isinstance(spoken, live.CommentaryAppendedEvent)
        assert speech.done() and not guidance.done() and not context.done()
        with pytest.raises(TimeoutError):
            await guidance.wait(timeout_seconds=0)
        await openai.send(
            "session.thinking.appended", client_event_id=context.event_id, start_ms=3, end_ms=4
        )
        await openai.send(
            "session.instructions.appended", client_event_id=guidance.event_id, start_ms=5, end_ms=6
        )
        accepted = await guidance.wait(timeout_seconds=_ACK_SECONDS)
        remembered = await context.wait(timeout_seconds=_ACK_SECONDS)
        assert accepted.start_ms == 5
        assert remembered.start_ms == 3


@pytest.mark.parametrize("nested", [True, False])
async def test_command_error_is_local_and_keeps_native_details(server, nested):
    openai, client = server
    observed: list[LiveEvent] = []
    voice = VoiceAgent(Agent(model=ScriptedModel([])), client=client)
    async with voice.stream("offer", on_event=observed.append) as stream:
        rejected = await stream.live.input_audio.mute()
        accepted = await stream.live.input_audio.unmute()
        mute = await openai.commands.get()
        unmute = await openai.commands.get()
        assert mute == {"type": "session.input_audio.mute", "event_id": rejected.event_id}
        assert unmute == {"type": "session.input_audio.unmute", "event_id": accepted.event_id}
        error = {"type": "invalid_request_error", "code": "invalid_state", "message": "refused"}
        if nested:
            error["client_event_id"] = rejected.event_id
        await openai.send(
            "error", error=error, client_event_id=accepted.event_id if nested else rejected.event_id
        )
        await openai.send("session.input_audio.unmuted", client_event_id=accepted.event_id)
        with pytest.raises(LiveCommandError, match="refused") as failure:
            await rejected.wait(timeout_seconds=_ACK_SECONDS)
        assert failure.value.event is observed[0]
        assert failure.value.event.error.code == "invalid_state"
        resumed = await accepted.wait(timeout_seconds=_ACK_SECONDS)
        assert resumed is observed[1]


async def test_automatic_rejections_reach_stream_and_hooks_without_resending(server):
    openai, client = server
    observed: list[LiveEvent] = []
    failures: list[VoiceDeliveryFailedEvent] = []

    class WatchDelivery(Plugin):
        @hook(VoiceDeliveryFailedEvent)
        def failed(self, event: VoiceDeliveryFailedEvent) -> None:
            failures.append(event)

    reply = [
        ModelChunk(text="Checking.", text_part=TextPartRef(0, TextPurpose.PROGRESS)),
        ModelChunk(text="Friday is free.", text_part=TextPartRef(1, TextPurpose.ANSWER)),
    ]
    model = ScriptedModel([reply, "So is Monday."])
    voice = VoiceAgent(Agent(model=model, plugins=[WatchDelivery()]), client=client)
    async with voice.stream("offer", on_event=observed.append) as stream:
        await openai.user("Is Friday free")
        delegation = await openai.delegate()
        progress = await openai.commands.get()
        answer = await openai.commands.get()
        await openai.send(
            "session.thinking.appended", client_event_id=answer["event_id"], start_ms=1, end_ms=2
        )
        error = {"type": "invalid_request_error", "code": "invalid_state", "message": "refused"}
        await openai.send(
            "error",
            error={**error, "client_event_id": answer["event_id"]},
            client_event_id=progress["event_id"],
        )
        await openai.send("error", error=error, client_event_id=progress["event_id"])
        await openai.send("error", error=error, client_event_id=answer["event_id"])
        await openai.user("What about Monday")
        following = await openai.delegate()
        delivered = await openai.commands.get()
        assert delivered["content"] == "So is Monday."
        assert delivered["delegation_id"] == following
        await openai.end()
        events = [event async for event in stream]
        result = await stream.result()

    assert failures == [
        VoiceDeliveryFailedEvent(
            ReplyChannel.SPOKEN, delegation, answer["event_id"], "invalid_state", "refused"
        ),
        VoiceDeliveryFailedEvent(
            ReplyChannel.SILENT, delegation, progress["event_id"], "invalid_state", "refused"
        ),
    ]
    assert [event for event in events if isinstance(event, VoiceDeliveryFailedEvent)] == failures
    assert len([event for event in observed if isinstance(event, live.ErrorEvent)]) == 3
    assert result.reason is VoiceEndReason.USER_LEFT
    assert openai.commands.empty()


async def test_confirmed_automatic_replies_and_manual_errors_stay_separate(server):
    openai, client = server
    voice = VoiceAgent(Agent(model=ScriptedModel(["Done."])), client=client)
    audio: list[bytes] = []
    async with voice.websocket(on_audio=audio.append) as stream:
        await openai.commands.get()
        await openai.user("Please check")
        await openai.delegate()
        answer = await openai.commands.get()
        await openai.send(
            "session.commentary.appended",
            client_event_id=answer["event_id"],
            start_ms=1,
            end_ms=2,
        )
        manual = await stream.live.commentary.append("One more thing.")
        await openai.commands.get()
        error = {"type": "invalid_request_error", "code": "invalid_state", "message": "refused"}
        for event_id in (answer["event_id"], manual.event_id, None):
            await openai.send("error", error=error, client_event_id=event_id)
        with pytest.raises(LiveCommandError, match="refused"):
            await manual.wait(timeout_seconds=_ACK_SECONDS)
        await openai.end()
        events = [event async for event in stream]
    assert not any(isinstance(event, VoiceDeliveryFailedEvent) for event in events)


async def test_native_options_updates_and_commands_share_one_socket(server):
    openai, client = server
    options = VoiceOptions(idle_timeout_s=60, wake_policy={"type": "speech"}, store=False)
    voice = VoiceAgent(Agent(model=ScriptedModel([])), provider_options=options, client=client)
    async with voice.stream("offer") as stream:
        assert openai.session["idle_timeout_s"] == 60
        assert openai.session["wake_policy"] == {"type": "speech"}
        assert openai.session["store"] is False
        update = await stream.live.update({"triggers": []})
        command = await openai.commands.get()
        assert command == {
            "type": "session.update",
            "session": {"triggers": []},
            "event_id": update.event_id,
        }
        await openai.send("session.updated", client_event_id=update.event_id, session={})
        updated = await update.wait(timeout_seconds=_ACK_SECONDS)
        assert updated.client_event_id == update.event_id
        await stream.live.send({"type": "decision.create", "event_id": "check"})
        decision = await openai.commands.get()
        assert decision == {"type": "decision.create", "event_id": "check"}
        with pytest.raises(ConfigError, match=r"live\.close"):
            await stream.live.send({"type": "session.close"})


async def test_observers_receive_replays_only_as_bytes_and_preserve_unknown_events(server):
    openai, client = server
    raw: list[bytes] = []
    events: list[LiveEvent] = []
    voice = VoiceAgent(Agent(model=ScriptedModel([])), client=client)
    async with voice.stream("offer", on_raw=raw.append, on_event=events.append) as stream:
        await openai.send("session.paused", event_id="pause")
        await openai.send("session.paused", event_id="pause")
        await openai.send("session.resumed")
        await openai.send("session.future", value="new")
        await openai.send("session.usage.updated", usage={"seconds": 2})
        await openai.send("session.usage.updated", usage={"seconds": 5})
        mute = await stream.live.input_audio.mute()
        await openai.send("session.input_audio.muted", client_event_id=mute.event_id)
        await mute.wait(timeout_seconds=_ACK_SECONDS)
        assert stream.live.usage is not None
        assert stream.live.usage.seconds == 5
        assert [event.type for event in events] == [
            "session.paused",
            "session.resumed",
            "session.future",
            "session.usage.updated",
            "session.usage.updated",
            "session.input_audio.muted",
        ]
        assert isinstance(events[2], UnknownLiveEvent)
        assert events[2].model_dump()["value"] == "new"
        assert len(raw) == 7
        assert raw[0] == raw[1] and isinstance(raw[0], bytes)
        assert json.loads(raw[3])["value"] == "new"


async def test_rejected_close_releases_queued_and_future_automatic_replies():
    async with asyncio.timeout(_DEADLINE_SECONDS), DeferredClose.start() as (openai, client):
        model = ScriptedModel(["Thursday is free.", "Friday is booked."])
        voice = VoiceAgent(Agent(model=model), client=client)
        async with voice.attach("live_call") as stream:
            closing = asyncio.create_task(stream.live.close(timeout_seconds=_DEADLINE_SECONDS))
            close = await openai.commands.get()
            assert close["type"] == "session.close"
            await openai.user("Check Thursday")
            first = await openai.delegate()
            async for event in stream:
                if (
                    isinstance(event, SessionStatusChangedEvent)
                    and event.status is SessionStatus.IDLE
                ):
                    break
            await stream.session.wait_until_idle()
            assert openai.commands.empty()
            with pytest.raises(SessionClosed):
                await stream.live.commentary.append("Manual message")
            await openai.send(
                "error",
                client_event_id=close["event_id"],
                error={"type": "invalid_request_error", "code": "invalid_state", "message": "busy"},
            )
            with pytest.raises(LiveCommandError, match="busy"):
                await closing
            await openai.user("Check Friday")
            second = await openai.delegate()
            async with asyncio.timeout(_ACK_SECONDS):
                queued = await openai.commands.get()
                following = await openai.commands.get()
            assert (queued["delegation_id"], queued["content"]) == (first, "Thursday is free.")
            assert (following["delegation_id"], following["content"]) == (
                second,
                "Friday is booked.",
            )
            assert openai.commands.empty()


async def test_close_is_shared_and_finishes_unconfirmed_commands(server):
    openai, client = server
    voice = VoiceAgent(Agent(model=ScriptedModel([])), client=client)
    async with voice.stream("offer") as stream:
        pending = await stream.live.thinking.append("In progress.")
        await openai.commands.get()
        first, second = await asyncio.gather(stream.live.close(), stream.live.close())
        result = await stream.result()
        assert first is second is result.closed
        assert result.reason is VoiceEndReason.CLOSE_REQUESTED
        assert result.usage is stream.live.usage
        with pytest.raises(SessionClosed):
            await pending.wait(timeout_seconds=_ACK_SECONDS)
        with pytest.raises(SessionClosed):
            await stream.live.commentary.append("Too late.")
    close = await openai.commands.get()
    assert close["type"] == "session.close"
    assert openai.commands.empty()
    assert openai.closed_over_http == []


async def test_callback_failure_does_not_reconnect_and_repeat_side_effects(server):
    openai, client = server

    def observe(event: LiveEvent) -> None:
        raise OSError(event.type)

    voice = VoiceAgent(Agent(model=ScriptedModel([])), client=client)
    async with voice.stream("offer", on_event=observe) as stream:
        await openai.send("session.paused")
        with pytest.raises(ProviderError, match="observer") as failure:
            await stream.result()
        assert isinstance(failure.value.__cause__, OSError)
    assert len(openai.closed_over_http) == 1
