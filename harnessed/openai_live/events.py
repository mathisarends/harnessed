from enum import StrEnum

from harnessed.events import RecordedEvent, TransientEvent
from harnessed.events.authoring import event

from .outbox import ReplyChannel


class Speaker(StrEnum):
    USER = "user"
    VOICE = "voice"


class VoiceEventKind(StrEnum):
    SPEECH = "voice.speech"
    SPEECH_DELTA = "voice.speech.delta"
    DELEGATION = "voice.delegation"
    DELIVERY_FAILED = "voice.delivery.failed"


@event(VoiceEventKind.SPEECH_DELTA)
class SpeechDeltaEvent(TransientEvent):
    speaker: Speaker
    text: str
    start_ms: int
    end_ms: int
    utterance_id: str


@event(VoiceEventKind.SPEECH)
class SpeechEvent(RecordedEvent):
    speaker: Speaker
    text: str
    start_ms: int
    end_ms: int
    utterance_id: str


@event(VoiceEventKind.DELEGATION)
class DelegationEvent(TransientEvent):
    delegation_id: str
    offset_ms: int
    video_frame_count: int = 0


@event(VoiceEventKind.DELIVERY_FAILED)
class VoiceDeliveryFailedEvent(TransientEvent):
    channel: ReplyChannel
    delegation_id: str | None
    client_event_id: str
    code: str
    message: str
