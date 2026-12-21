from harnessed.integrations.openai_live import (
    Speaker,
    SpeechDeltaEvent,
    SpeechEvent,
    SpeechFragment,
    Transcript,
)


def _caller(text: str, start_ms: int, end_ms: int) -> SpeechFragment:
    return SpeechFragment(Speaker.CALLER, text, start_ms, end_ms)


def _voice(text: str, start_ms: int, end_ms: int) -> SpeechFragment:
    return SpeechFragment(Speaker.VOICE, text, start_ms, end_ms)


def _spoken(transcript: Transcript) -> list[tuple[Speaker, str]]:
    return [(event.speaker, event.text) for event in transcript.utterances]


def test_fragments_grow_one_utterance_and_keep_their_spacing():
    transcript = Transcript()

    first = transcript.add(_caller("Book", 0, 200))
    second = transcript.add(_caller(" Thursday", 200, 600))
    finished = transcript.finish(Speaker.CALLER)

    assert [event.text for event in (*first, *second)] == ["Book", " Thursday"]
    identities = {event.utterance_id for event in (*first, *second, *finished)}
    assert len(identities) == 1
    assert [(event.text, event.start_ms, event.end_ms) for event in finished] == [
        ("Book Thursday", 0, 600)
    ]


def test_a_long_pause_finishes_the_utterance_before_the_next_one():
    transcript = Transcript()
    transcript.add(_caller("Book Thursday", 0, 600))

    events = transcript.add(_caller("Wait", 1_600, 1_800))

    assert [type(event) for event in events] == [SpeechEvent, SpeechDeltaEvent]
    assert [event.text for event in events] == ["Book Thursday", "Wait"]


def test_the_other_speaker_taking_over_finishes_the_utterance():
    transcript = Transcript()
    transcript.add(_voice("Which day?", 0, 600))

    events = transcript.add(_caller("Thursday", 1_000, 1_400))
    transcript.add(_voice("Done", 1_800, 2_000))

    assert [event.text for event in events] == ["Which day?", "Thursday"]
    assert _spoken(transcript) == [
        (Speaker.VOICE, "Which day?"),
        (Speaker.CALLER, "Thursday"),
        (Speaker.VOICE, "Done"),
    ]


def test_overlapping_speech_grows_both_utterances():
    transcript = Transcript()
    transcript.add(_caller("Book", 0, 500))
    transcript.add(_voice("Sure", 400, 700))
    transcript.add(_caller(" Thursday", 500, 1_000))

    assert _spoken(transcript) == [(Speaker.CALLER, "Book Thursday"), (Speaker.VOICE, "Sure")]


def test_a_transcript_follows_the_timeline_instead_of_the_arrival():
    transcript = Transcript()
    transcript.add(_voice("Hello", 2_000, 2_400))
    transcript.add(_caller("Hi", 500, 700))

    assert _spoken(transcript) == [(Speaker.CALLER, "Hi"), (Speaker.VOICE, "Hello")]


def test_silence_is_not_an_utterance():
    transcript = Transcript()
    transcript.add(_caller("  ", 0, 200))

    assert transcript.finish(Speaker.CALLER) == ()
    assert transcript.finish(Speaker.VOICE) == ()
    assert transcript.utterances == ()
