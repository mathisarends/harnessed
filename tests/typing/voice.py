from typing import assert_type

from harnessed import Agent, Session
from harnessed.integrations.openai_live import (
    Announcements,
    CallEndReason,
    CallResult,
    Speaker,
    SpeechDeltaEvent,
    SpeechEvent,
    SpeechFragment,
    Transcript,
    Voice,
    VoiceAgent,
    VoiceCall,
    VoiceInstructions,
    VoiceModel,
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
    async with voice.stream("offer", session=session) as call:
        assert_type(call, VoiceCall)
        assert_type(call.answer, str)
        assert_type(call.session, Session)
        assert_type(call.transcript, tuple[SpeechEvent, ...])
        async for event in call:
            match event:
                case SpeechEvent(speaker=speaker, text=text):
                    assert_type(speaker, Speaker)
                    assert_type(text, str)
    result = await call.result()
    assert_type(result, CallResult)
    assert_type(result.reason, CallEndReason)


transcript = Transcript()
events = transcript.add(SpeechFragment(Speaker.CALLER, "Hello", 0, 200))
assert_type(events, tuple[SpeechEvent | SpeechDeltaEvent, ...])
