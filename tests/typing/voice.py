from typing import assert_type

from openai.types.live import (
    CommentaryAppendedEvent,
    InputAudioMutedEvent,
    InputAudioUnmutedEvent,
    InstructionsAppendedEvent,
    SessionClosedEvent,
    SessionStartedEvent,
    SessionUpdatedEvent,
    SessionUsage,
    ThinkingAppendedEvent,
)

from harnessed import Agent, Session
from harnessed.integrations.openai_live import (
    Announcements,
    DelegationEvent,
    DelegationVideoDeltaEvent,
    LiveControl,
    LiveEvent,
    LiveReceipt,
    ReplyChannel,
    SocketControl,
    SocketVoiceStream,
    Speaker,
    SpeechDeltaEvent,
    SpeechEvent,
    SpeechFragment,
    Transcript,
    Voice,
    VoiceAgent,
    VoiceConversation,
    VoiceDeliveryFailedEvent,
    VoiceEndReason,
    VoiceInstructions,
    VoiceModel,
    VoiceOptions,
    VoiceResult,
    VoiceStream,
)

voice = VoiceAgent(Agent(), voice=Voice.CEDAR, instructions="Be brief.")
VoiceAgent(Agent(), model=VoiceModel.GPT_LIVE_1_1, voice="cedar")
options = VoiceOptions(wake_policy={"type": "speech"}, store=False)
VoiceAgent(Agent(), provider_options=options)
VoiceAgent(
    Agent(),
    instructions=VoiceInstructions(persona="Be brief.", backchannels=""),
    answer_instructions="One sentence.",
    announcements=Announcements(not_heard="Pardon?"),
)
VoiceAgent(Agent(), voice=5)  # ty: ignore[invalid-argument-type]
VoiceAgent("agent")  # ty: ignore[invalid-argument-type]


async def take(session: Session) -> None:
    events: list[LiveEvent] = []
    messages: list[bytes] = []
    async with voice.stream(
        "offer", session=session, on_event=events.append, on_raw=messages.append
    ) as stream:
        assert_type(stream, VoiceStream)
        assert_type(stream.live, LiveControl)
        assert_type(stream.sdp_answer, str)
        assert_type(stream.session, Session)
        assert_type(stream.transcript, tuple[SpeechEvent, ...])
        async for event in stream:
            match event:
                case DelegationEvent(video_frame_count=count):
                    assert_type(count, int)
                case VoiceDeliveryFailedEvent() as failure:
                    assert_type(failure.channel, ReplyChannel)
                    assert_type(failure.delegation_id, str | None)
                    assert_type(failure.client_event_id, str)
                    assert_type(failure.code, str)
                    assert_type(failure.message, str)
                case SpeechEvent(speaker=speaker, text=text):
                    assert_type(speaker, Speaker)
                    assert_type(text, str)
    result = await stream.result()
    assert_type(result, VoiceResult)
    assert_type(result.reason, VoiceEndReason)
    assert_type(result.usage, SessionUsage | None)
    assert_type(result.closed, SessionClosedEvent | None)


async def transports() -> None:
    audio: list[bytes] = []
    async with voice.websocket(
        audio_format={"type": "audio/pcm", "rate": 16000}, on_audio=audio.append
    ) as primary:
        assert_type(primary, SocketVoiceStream)
        assert_type(primary.live, SocketControl)
        assert_type(primary.started, SessionStartedEvent)
        await primary.live.input_audio.append(b"\x00\x00")
        muted = await primary.live.input_audio.mute()
        assert_type(muted, LiveReceipt[InputAudioMutedEvent])
    async with voice.attach("live_existing") as sideband:
        assert_type(sideband, VoiceConversation[LiveControl])
        assert_type(sideband.live, LiveControl)
        audio_input = sideband.live.input_audio
        await audio_input.append(b"")  # ty: ignore[missing-attribute]


def observe(event: LiveEvent) -> None:
    if isinstance(event, DelegationVideoDeltaEvent):
        assert_type(event.delegation_id, str)
        assert_type(event.frame_index, int)
        assert_type(event.delta, str)


async def control(live: LiveControl) -> None:
    assert_type(live.usage, SessionUsage | None)
    assert_type(live.session_id, str)
    instructions = await live.instructions.append("Use formal address.")
    assert_type(instructions, LiveReceipt[InstructionsAppendedEvent])
    assert_type(instructions.event_id, str)
    accepted = await instructions.wait(timeout_seconds=2)
    assert_type(accepted, InstructionsAppendedEvent)
    thought = await live.thinking.append("The shop is open.", delegation_id="a")
    assert_type(thought, LiveReceipt[ThinkingAppendedEvent])
    spoken = await live.commentary.append("Welcome.")
    assert_type(spoken, LiveReceipt[CommentaryAppendedEvent])
    muted = await live.input_audio.mute()
    assert_type(muted, LiveReceipt[InputAudioMutedEvent])
    unmuted = await live.input_audio.unmute()
    assert_type(unmuted, LiveReceipt[InputAudioUnmutedEvent])
    updated = await live.update({"triggers": []})
    assert_type(updated, LiveReceipt[SessionUpdatedEvent])
    await live.send({"type": "decision.create", "event_id": "example"})
    closed = await live.close()
    assert_type(closed, SessionClosedEvent)


transcript = Transcript()
events = transcript.add(SpeechFragment(Speaker.USER, "Hello", 0, 200))
assert_type(events, tuple[SpeechEvent | SpeechDeltaEvent, ...])
