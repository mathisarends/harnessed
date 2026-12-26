import asyncio
from collections.abc import AsyncIterator

import pytest

from examples.applications._simulated_openai import SimulatedOpenAI, Simulation
from harnessed import Agent
from harnessed.integrations.openai_live import (
    Announcements,
    DelegationEvent,
    DelegationVideoDeltaEvent,
    LiveEvent,
    VoiceAgent,
)
from harnessed.models import ImagePart, ImageReference, InputOrigin, TextPart, UserMessage
from harnessed.testing import ScriptedModel
from tests._clock import advancing_clock

_DEADLINE_SECONDS = 20
_PNG = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
_PNG_INVALID_PIXELS_VALID_CHECKSUM = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR4eHh4eHh4eHh4eEWdovUAAAAASUVORK5CYII="
)
_JPEG = (
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIs"
    "IxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACP/EABQQAQAA"
    "AAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AP7//2Q=="
)


@pytest.fixture
async def server() -> AsyncIterator[Simulation[SimulatedOpenAI]]:
    async with asyncio.timeout(_DEADLINE_SECONDS), SimulatedOpenAI.start() as running:
        yield running


def _requests(model: ScriptedModel) -> list[UserMessage]:
    return [
        message
        for message in model.requests[-1].messages
        if isinstance(message, UserMessage) and message.origin is InputOrigin.USER
    ]


async def test_video_joins_speech_in_frame_order_with_reordered_and_repeated_chunks(server):
    openai, client = server
    model = ScriptedModel(["A dot."])
    voice = VoiceAgent(Agent(model=model), client=client)
    native: list[LiveEvent] = []
    async with voice.stream("offer", on_event=native.append) as stream:
        await openai.user("What changed")
        delegation = await openai.delegate(video_frame_count=2)
        await openai.video(delegation, _JPEG, frame_index=1, mime_type="image/jpeg")
        await openai.video(delegation, _PNG[5:], chunk_index=1, chunk_count=2)
        await openai.video(delegation, _PNG[5:], chunk_index=1, chunk_count=2)
        await openai.video(delegation, _PNG[:5], chunk_count=2)
        answer = await openai.commands.get()
        assert answer["content"] == "A dot."
        assert answer["delegation_id"] == delegation
        await openai.end()
        seen = [event async for event in stream]
        stored = [
            message for message in stream.session.messages if isinstance(message, UserMessage)
        ]

    [event] = [item for item in seen if isinstance(item, DelegationEvent)]
    assert event.video_frame_count == 2
    chunks = [item for item in native if isinstance(item, DelegationVideoDeltaEvent)]
    assert [item.frame_index for item in chunks] == [1, 0, 0, 0]
    assert all(item.delegation_id == delegation for item in chunks)
    assert not any(isinstance(item, DelegationVideoDeltaEvent) for item in seen)
    [request] = _requests(model)
    assert request.content == (
        TextPart("What changed"),
        ImagePart(f"data:image/png;base64,{_PNG}"),
        ImagePart(f"data:image/jpeg;base64,{_JPEG}"),
    )
    text, first, second = stored[0].content
    assert text == TextPart("What changed")
    assert isinstance(first, ImageReference) and first.asset.media_type == "image/png"
    assert isinstance(second, ImageReference) and second.asset.media_type == "image/jpeg"


async def test_camera_only_request_does_not_invent_transcript_or_repeat_previous_image(server):
    openai, client = server
    model = ScriptedModel(["An image.", "All clear."])
    voice = VoiceAgent(Agent(model=model), client=client)
    async with voice.attach("live_call") as stream:
        delegation = await openai.delegate(video_frame_count=1)
        await openai.video("unrelated", _JPEG)
        await openai.video(delegation, _PNG)
        answer = await openai.commands.get()
        assert answer["delegation_id"] == delegation
        assert answer["content"] == "An image."
        assert stream.transcript == ()
        await openai.video(delegation, _JPEG)
        await openai.user("Thanks")
        await openai.delegate()
        await openai.spoken()
    first, second = _requests(model)
    assert first.content == (ImagePart(f"data:image/png;base64,{_PNG}"),)
    assert second.content == "Thanks"


@pytest.mark.parametrize(
    ("first_count", "expected_images"),
    [
        pytest.param(1, ["image/png"], id="two-camera-requests"),
        pytest.param(0, [], id="speech-then-camera"),
    ],
)
async def test_interleaved_delegations_keep_their_own_frames_and_words(
    server, first_count, expected_images
):
    openai, client = server
    model = ScriptedModel(["First.", "Second."])
    voice = VoiceAgent(Agent(model=model), client=client)
    async with voice.stream("offer") as stream:
        await openai.user("First photo")
        first = await openai.delegate(video_frame_count=first_count)
        await openai.user("Second photo")
        second = await openai.delegate(video_frame_count=1)
        await openai.video(second, _JPEG, mime_type="image/jpeg")
        if first_count:
            await openai.video(first, _PNG)
        command = await openai.commands.get()
        if command["delegation_id"] == first:
            command = await openai.commands.get()
        assert command["delegation_id"] == second
        await openai.end()
        await stream.result()
        stored = [item for item in stream.session.messages if isinstance(item, UserMessage)]
    assert [item.text for item in stored] == ["First photo", "Second photo"]
    first_images = [
        part.asset.media_type for part in stored[0].content if isinstance(part, ImageReference)
    ]
    assert first_images == expected_images
    assert stored[1].content[1].asset.media_type == "image/jpeg"


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"delta": "!invalid!"}, id="invalid-base64"),
        pytest.param({"delta": "bm90IGFuIGltYWdl"}, id="text-as-png"),
        pytest.param({"mime_type": "image/jpeg"}, id="png-as-jpeg"),
        pytest.param({"delta": _JPEG}, id="jpeg-as-png"),
        pytest.param({"delta": _PNG[:-16]}, id="truncated-png"),
        pytest.param({"delta": _PNG[:-4]}, id="incomplete-png-checksum"),
        pytest.param({"delta": _PNG_INVALID_PIXELS_VALID_CHECKSUM}, id="corrupt-png-pixels"),
        pytest.param({"delta": _JPEG[:-8], "mime_type": "image/jpeg"}, id="truncated-jpeg"),
        pytest.param({"mime_type": "text/html"}, id="unsupported-media"),
        pytest.param({"chunk_index": 1}, id="chunk-outside-frame"),
        pytest.param({"frame_index": 2}, id="frame-outside-delegation"),
        pytest.param({"chunk_count": 0}, id="no-chunks"),
    ],
)
async def test_a_bad_frame_fails_only_its_request(server, change):
    openai, client = server
    model = ScriptedModel(["Done."])
    voice = VoiceAgent(
        Agent(model=model),
        client=client,
        announcements=Announcements(video_unavailable="Show it again."),
    )
    async with voice.stream("offer"):
        await openai.user("Read the label")
        delegation = await openai.delegate(video_frame_count=1)
        fields = {"delta": _PNG, **change}
        await openai.video(delegation, **fields)
        failed = await openai.commands.get()
        assert failed["delegation_id"] == delegation
        assert failed["content"] == "Show it again."
        assert not model.requests
        await openai.user("Start over")
        await openai.delegate()
        await openai.spoken()
    [request] = _requests(model)
    assert request.content == "Start over"


async def test_conflicting_chunks_are_rejected_without_using_a_partial_image(server):
    openai, client = server
    model = ScriptedModel([])
    voice = VoiceAgent(Agent(model=model), client=client)
    async with voice.stream("offer"):
        delegation = await openai.delegate(video_frame_count=1)
        await openai.video(delegation, "AQ", chunk_count=2)
        await openai.video(delegation, "Ag", chunk_count=2)
        await openai.video(delegation, "==", chunk_index=1, chunk_count=2)
        answer = await openai.spoken()
        assert answer == Announcements().video_unavailable
    assert not model.requests


async def test_late_transcript_is_attached_while_the_camera_is_still_sending(server):
    openai, client = server
    model = ScriptedModel(["A dot."])
    voice = VoiceAgent(Agent(model=model), client=client)
    async with voice.stream("offer"):
        openai.time_ms = 4000
        delegation = await openai.delegate(video_frame_count=1)
        openai.time_ms = 1000
        await openai.user("What is this")
        await openai.video(delegation, _PNG)
        answer = await openai.commands.get()
        assert answer["delegation_id"] == delegation
    [request] = _requests(model)
    assert request.content == (TextPart("What is this"), ImagePart(f"data:image/png;base64,{_PNG}"))


async def test_missing_frame_times_out_without_blocking_confirmations_or_leaking_images(server):
    openai, client = server
    model = ScriptedModel(["Later."])
    voice = VoiceAgent(Agent(model=model), client=client)
    async with voice.stream("offer") as stream:
        with advancing_clock() as clock:
            delegation = await openai.delegate(video_frame_count=2)
            await openai.video(delegation, _PNG)
            receipt = await stream.live.input_audio.mute()
            await openai.commands.get()
            await openai.send("session.input_audio.muted", client_event_id=receipt.event_id)
            await receipt.wait(timeout_seconds=_DEADLINE_SECONDS)
            await clock.advance(4)
            failure = await openai.commands.get()
            assert failure["content"] == Announcements().video_unavailable
            assert failure["delegation_id"] == delegation
        await openai.video(delegation, _PNG, frame_index=1)
        await openai.user("Next")
        await openai.delegate()
        await openai.spoken()
    [request] = _requests(model)
    assert request.content == "Next"
