from typing import assert_type

from openai.types.live import SessionClosedEvent, SessionUsage

from harnessed import Agent, Session
from harnessed.integrations.openai_live import (
    Announcements,
    Speaker,
    SpeechDeltaEvent,
    SpeechEvent,
    SpeechFragment,
    Transcript,
    Voice,
    VoiceAgent,
    VoiceEndReason,
    VoiceInstructions,
    VoiceModel,
    VoiceResult,
    VoiceStream,
)

voice = VoiceAgent(Agent(), voice=Voice.CEDAR, instructions="Be brief.")
VoiceAgent(Agent(), model=VoiceModel.GPT_LIVE_1_1, voice="cedar")
VoiceAgent(
    Agent(),
    instructions=VoiceInstructions(persona="Be brief.", backchannels=""),
    answer_instructions="One sentence.",
    announcements=Announcements(not_heard="Pardon?"),
)
VoiceAgent(Agent(), voice=5)  # ty: ignore[invalid-argument-type]
VoiceAgent("agent")  # ty: ignore[invalid-argument-type]


async def take(session: Session) -> None:
    async with voice.stream("offer", session=session) as stream:
        assert_type(stream, VoiceStream)
        assert_type(stream.sdp_answer, str)
        assert_type(stream.session, Session)
        assert_type(stream.transcript, tuple[SpeechEvent, ...])
        async for event in stream:
            match event:
                case SpeechEvent(speaker=speaker, text=text):
                    assert_type(speaker, Speaker)
                    assert_type(text, str)
    result = await stream.result()
    assert_type(result, VoiceResult)
    assert_type(result.reason, VoiceEndReason)
    assert_type(result.usage, SessionUsage | None)
    assert_type(result.closed, SessionClosedEvent | None)


transcript = Transcript()
events = transcript.add(SpeechFragment(Speaker.USER, "Hello", 0, 200))
assert_type(events, tuple[SpeechEvent | SpeechDeltaEvent, ...])
