import asyncio
from collections.abc import AsyncIterable, AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import get_args

import httpx2
import pytest
from openai.types.live import BuiltInVoice

from examples.applications._simulated_openai import SimulatedOpenAI, Simulation
from harnessed import Agent, ApprovalRules, Approvals, Inject, Plugin, ToolContext, hook, tool
from harnessed.errors import (
    AuthError,
    ConfigError,
    InvalidRequest,
    ProviderUnavailable,
    SessionStateError,
)
from harnessed.events import (
    ApprovalNeededEvent,
    InboxAddedEvent,
    SessionStatus,
    SessionStatusChangedEvent,
    TextDeltaEvent,
    ToolCallFinishedEvent,
)
from harnessed.integrations.openai_live import (
    Announcements,
    DelegationEvent,
    SpeechDeltaEvent,
    SpeechEvent,
    Voice,
    VoiceAgent,
    VoiceEndReason,
    VoiceInstructions,
)
from harnessed.models import (
    InputOrigin,
    ModelChunk,
    ModelRequest,
    Role,
    StopReason,
    TextPartRef,
    TextPurpose,
    ToolCall,
    ToolDefinition,
    UserMessage,
)
from harnessed.sessions.hooks import SessionAppended
from harnessed.testing import ScriptedModel, call
from tests._clock import advancing_clock
from tests._commits import CommitRecorder

_DEADLINE_SECONDS = 20


class Calendar(Plugin):
    @tool(description="Book an appointment for a day.")
    async def book(self, day: str) -> str:
        return f"Booked {day}"


class UnstableOpenAI(SimulatedOpenAI):
    def __init__(self) -> None:
        super().__init__()
        self.create_status = 200
        self._sent: list[str] = []

    async def transmit(self, message: str) -> None:
        self._sent.append(message)
        await super().transmit(message)

    async def drop(self) -> None:
        assert self.connection is not None
        self.connected.clear()
        await self.connection.close(code=1011)

    async def replay(self) -> None:
        for message in self._sent:
            await super().transmit(message)

    def respond(self, request: httpx2.Request) -> httpx2.Response:
        if self.create_status != 200:
            return httpx2.Response(self.create_status, json={"error": {"message": "refused"}})
        return super().respond(request)


class Unreachable:
    def __init__(self) -> None:
        self.attempts = 0

    @asynccontextmanager
    async def connect(self, *, session_id: str) -> AsyncIterator[None]:
        self.attempts += 1
        raise ConnectionRefusedError(session_id)
        yield


@pytest.fixture
async def simulated() -> AsyncIterator[Simulation[UnstableOpenAI]]:
    async with asyncio.timeout(_DEADLINE_SECONDS), UnstableOpenAI.start() as running:
        yield running


async def _collect[E](stream: AsyncIterable[object], kind: type[E]) -> E:
    async for event in stream:
        if isinstance(event, kind):
            return event
    raise AssertionError(f"The conversation ended without {kind.__name__}")


def _user_texts(request: ModelRequest) -> list[str]:
    return [message.text for message in request.messages if message.type == Role.USER]


async def test_a_spoken_request_runs_the_agent_and_its_answer_is_spoken(simulated):
    openai, client = simulated
    model = ScriptedModel([call(Calendar.book, day="Thursday"), "Thursday is booked."])
    agent = Agent(
        model=model,
        approvals=Approvals(rules=ApprovalRules(allow=[Calendar.book])),
        plugins=[Calendar()],
    )

    async with VoiceAgent(agent, client=client).stream("offer") as stream:
        await openai.user("Book Thursday")
        delegation_id = await openai.delegate()
        command = await openai.commands.get()
        await openai.end()
        events = [event async for event in stream]
        result = await stream.result()

    assert stream.sdp_answer == "answer to offer"
    assert command["type"] == "session.commentary.append"
    assert command["content"] == "Thursday is booked."
    assert command["delegation_id"] == delegation_id
    assert [event.result.text for event in events if isinstance(event, ToolCallFinishedEvent)] == [
        "Booked Thursday"
    ]
    assert [event.text for event in events if isinstance(event, SpeechEvent)] == ["Book Thursday"]
    assert result.reason is VoiceEndReason.USER_LEFT
    assert result.duration_seconds == 1.0
    assert [event.text for event in result.transcript] == ["Book Thursday"]
    assert openai.closed_over_http == []


async def test_the_request_is_the_users_word_and_the_voice_stays_context(simulated):
    openai, client = simulated
    voice = VoiceAgent(Agent(model=ScriptedModel(["Noted."])), client=client)

    async with voice.stream("offer") as stream:
        await openai.voice("Thursday or Friday")
        await openai.user("The first one")
        await openai.delegate()
        await openai.spoken()
        messages = [item for item in stream.session.messages if isinstance(item, UserMessage)]

    request, dialogue = messages
    assert (request.text, request.origin) == ("The first one", InputOrigin.USER)
    assert dialogue.origin is InputOrigin.APPLICATION
    assert dialogue.text.endswith("voice: Thursday or Friday\nuser: The first one")


async def test_progress_parts_and_tool_updates_are_silent_but_the_answer_is_spoken(simulated):
    openai, client = simulated

    class Lookup(Plugin):
        @tool
        async def lookup(self, *, context: Inject[ToolContext]) -> str:
            await context.progress("Waiting for the calendar.")
            return "free"

    progress = TextPartRef(0, TextPurpose.PROGRESS)
    checking = [
        ModelChunk(text="Checking Thursday.", text_part=progress, reasoning="private"),
        ModelChunk(tool_call=ToolCall("lookup", {})),
        ModelChunk(stop_reason=StopReason.TOOL_CALLS),
    ]
    answer = [
        ModelChunk(text="I have the result.", text_part=progress),
        ModelChunk(text="Thursday is free.", text_part=TextPartRef(1, TextPurpose.ANSWER)),
    ]
    agent = Agent(
        model=ScriptedModel([checking, answer]),
        approvals=Approvals(rules=ApprovalRules(allow=[Lookup.lookup])),
        plugins=[Lookup()],
    )
    async with VoiceAgent(agent, client=client).stream("offer"):
        await openai.user("Is Thursday free")
        delegation_id = await openai.delegate()
        commands = [await openai.commands.get() for _ in range(4)]

    assert [(item["type"], item["content"], item["delegation_id"]) for item in commands] == [
        ("session.thinking.append", "Checking Thursday.", delegation_id),
        ("session.thinking.append", "Waiting for the calendar.", delegation_id),
        ("session.thinking.append", "I have the result.", delegation_id),
        ("session.commentary.append", "Thursday is free.", delegation_id),
    ]


async def test_hosted_delegations_do_not_run_the_local_agent(simulated):
    openai, client = simulated
    model = ScriptedModel(["Not called."])
    async with VoiceAgent(Agent(model=model), client=client).stream("offer") as stream:
        await openai.user("Book a table")
        await openai.send(
            "session.delegation.created",
            delegation={"id": "hosted", "type": "delegation", "target": "responses"},
            offset_ms=openai.time_ms,
        )
        await openai.end()
        events = [event async for event in stream]

    assert [event.text for event in events if isinstance(event, SpeechEvent)] == ["Book a table"]
    assert not any(isinstance(event, DelegationEvent) for event in events)
    assert model.requests == []


async def test_final_usage_is_a_snapshot_with_the_native_close_reason(simulated):
    openai, client = simulated
    agent = Agent(model=ScriptedModel([]))
    async with VoiceAgent(agent, client=client).stream("offer") as stream:
        await openai.send("session.usage.updated", usage={"seconds": 12})
        await openai.send("session.usage.updated", usage={"seconds": 15})
        await openai.send(
            "session.closed",
            reason="expired",
            session={},
            usage={"seconds": 17, "active_seconds": 10, "paused_seconds": 7},
        )
        result = await stream.result()

    assert result.reason is VoiceEndReason.EXPIRED
    assert result.duration_seconds == 17
    assert result.usage is not None
    assert (result.usage.active_seconds, result.usage.paused_seconds) == (10, 7)
    assert result.closed is not None
    assert result.closed.reason == "expired"


async def test_the_voice_prompt_names_the_tools_and_closes_the_browser_channel(simulated):
    openai, client = simulated
    voice = VoiceAgent(
        Agent(model=ScriptedModel([]), plugins=[Calendar()]),
        voice=Voice.CEDAR,
        instructions="You are Nova.",
        provider_options={"store": True, "delegation": {"acknowledgement_delay_ms": 300}},
        client=client,
    )

    async with voice.stream("offer"):
        session = openai.session

    assert session["instructions"].startswith("You are Nova.\n")
    assert "- book: Book an appointment for a day.\n\nDelegate" in session["instructions"]
    assert session["model"] == "gpt-live-1.2"
    assert session["delegation"] == {"type": "client", "acknowledgement_delay_ms": 300}
    assert session["audio"] == {"output": {"voice": "cedar"}}
    assert session["store"] is True
    assert session["client"]["data_channel"] == {
        "allowed_client_events": [],
        "allowed_server_events": [],
    }


async def test_an_approval_is_announced_and_a_spoken_yes_does_not_grant_it(simulated):
    openai, client = simulated
    model = ScriptedModel([call(Calendar.book, day="Thursday"), "Thursday is booked."])
    agent = Agent(
        model=model,
        approvals=Approvals(rules=ApprovalRules(ask=[Calendar.book])),
        plugins=[Calendar()],
    )

    async with VoiceAgent(agent, client=client).stream("offer") as stream:
        await openai.user("Book Thursday")
        await openai.delegate()
        needed = await _collect(stream, ApprovalNeededEvent)
        announcement = await openai.spoken()
        await openai.user("Yes")
        await openai.delegate()
        confirmation = await _collect(stream, SpeechEvent)
        pending = [item.request_id for item in stream.session.approvals.pending]
        await stream.session.approvals.allow(needed.request_id)
        answer = await openai.spoken()

    assert "'book' waits for approval" in announcement
    assert confirmation.text == "Yes"
    assert pending == [needed.request_id]
    assert answer == "Thursday is booked."


async def test_a_correction_joins_the_running_turn(simulated):
    openai, client = simulated
    started = asyncio.Event()
    corrected = asyncio.Event()

    class SlowCalendar(Plugin):
        @tool
        async def look_up(self) -> str:
            started.set()
            await asyncio.wait_for(corrected.wait(), _DEADLINE_SECONDS)
            return "free"

        @hook(SessionAppended)
        def steered(self, event: SessionAppended) -> None:
            if isinstance(event.event, InboxAddedEvent) and started.is_set():
                corrected.set()

    model = ScriptedModel([call(SlowCalendar.look_up), "Friday is free."])
    agent = Agent(
        model=model,
        approvals=Approvals(rules=ApprovalRules(allow=[SlowCalendar.look_up])),
        plugins=[SlowCalendar()],
    )

    async with VoiceAgent(agent, client=client).stream("offer"):
        await openai.user("Is Thursday free")
        await openai.delegate()
        await asyncio.wait_for(started.wait(), _DEADLINE_SECONDS)
        await openai.user("No, Friday")
        correction_id = await openai.delegate()
        command = await openai.commands.get()

    first, second = model.requests
    assert _user_texts(first) == ["Is Thursday free"]
    assert _user_texts(second) == ["Is Thursday free", "No, Friday"]
    assert (command["content"], command["delegation_id"]) == ("Friday is free.", correction_id)


async def test_a_late_transcript_still_reaches_the_agent(simulated):
    openai, client = simulated
    model = ScriptedModel(["Booked."])

    async with VoiceAgent(Agent(model=model), client=client).stream("offer"):
        openai.time_ms = 5_000
        await openai.delegate()
        reply = await openai.spoken()
        openai.time_ms = 1_000
        await openai.user("Book Thursday")
        answer = await openai.spoken()

    assert reply.startswith("I did not catch the request")
    assert answer == "Booked."
    assert _user_texts(model.requests[0]) == ["Book Thursday"]


def test_every_section_of_the_voice_prompt_can_be_replaced():
    instructions = VoiceInstructions(
        persona="You are Nova.",
        backchannels="None.",
        interruptions="Finish your sentence.",
        capabilities="- Appointments",
        delegation="Always ask the backend.",
    )

    assert instructions.render(()) == (
        "You are Nova.\n\n"
        "Backchannel policy: None.\n\n"
        "Interruption policy: Finish your sentence.\n\n"
        "Delegation policy:\nBackend tools:\n- Appointments\n\nAlways ask the backend."
    )


def test_empty_sections_leave_the_voice_prompt():
    instructions = VoiceInstructions(
        persona="The whole prompt.",
        backchannels="",
        interruptions="",
        capabilities="",
        delegation="",
    )

    assert instructions.render(()) == "The whole prompt."


async def test_an_application_renders_its_own_voice_prompt(simulated):
    openai, client = simulated

    class Script(VoiceInstructions):
        def render(self, tools: Sequence[ToolDefinition]) -> str:
            return f"Own prompt with {[tool.name for tool in tools]}"

    agent = Agent(model=ScriptedModel([]), plugins=[Calendar()])
    async with VoiceAgent(agent, instructions=Script(), client=client).stream("offer"):
        instructions = openai.session["instructions"]

    assert instructions == "Own prompt with ['book']"


async def test_answer_instructions_and_announcements_can_be_replaced(simulated):
    openai, client = simulated
    model = ScriptedModel([call(Calendar.book, day="Thursday")])
    approvals = Approvals(rules=ApprovalRules(ask=[Calendar.book]))
    voice = VoiceAgent(
        Agent(model=model, approvals=approvals, plugins=[Calendar()]),
        answer_instructions="Antworte in einem Satz.",
        announcements=Announcements(
            approval="Bitte {action} in der App bestätigen.",
            unfinished="Das hat nicht geklappt.",
            not_heard="Wie bitte?",
        ),
        client=client,
    )

    async with voice.stream("offer") as stream:
        await openai.delegate()
        not_heard = await openai.spoken()
        await openai.user("Book Thursday")
        await openai.delegate()
        needed = await _collect(stream, ApprovalNeededEvent)
        approval = await openai.spoken()
        await stream.session.approvals.allow(needed.request_id)
        unfinished = await openai.spoken()

    assert not_heard == "Wie bitte?"
    assert approval == "Bitte book in der App bestätigen."
    assert unfinished == "Das hat nicht geklappt."
    texts = [message.text for message in model.requests[0].messages]
    assert any("Antworte in einem Satz." in text for text in texts)
    assert not any("live voice conversation" in text for text in texts)


async def test_a_failed_turn_is_reported_instead_of_silence(simulated):
    openai, client = simulated

    async with VoiceAgent(Agent(model=ScriptedModel([])), client=client).stream("offer") as stream:
        await openai.user("Book Thursday")
        await openai.delegate()
        reply = await openai.spoken()
        await openai.end()
        result = await stream.result()

    assert reply.startswith("I could not finish this request")
    assert result.reason is VoiceEndReason.USER_LEFT


async def test_a_shared_session_continues_in_writing_after_the_conversation(simulated):
    openai, client = simulated
    model = ScriptedModel(["Hello.", "You wrote hi.", "Goodbye."])
    agent = Agent(model=model)

    async with agent.session() as session:
        await session.run("Hi")
        async with VoiceAgent(agent, client=client).stream("offer", session=session) as stream:
            await openai.user("What did I write")
            await openai.delegate()
            await openai.spoken()
            await openai.voice("You wrote hi")
            await openai.user("Thanks")
            await openai.end()
            await stream.result()
        after = await session.run("Bye")

    assert after.text == "Goodbye."
    _, in_call, written = model.requests
    assert _user_texts(in_call) == ["Hi", "What did I write"]
    assert any("live voice conversation" in message.text for message in in_call.messages)
    assert any(message.text.endswith("no longer apply.") for message in written.messages)
    assert _user_texts(written)[-2].endswith("voice: You wrote hi\nuser: Thanks")


async def test_detach_keeps_an_unsubmitted_correction_in_the_shared_session(simulated):
    openai, client = simulated
    model = ScriptedModel(["Friday."])
    agent = Agent(model=model)
    voice = VoiceAgent(agent, client=client)
    async with agent.session() as session:
        async with voice.attach("live_call", session=session) as stream:
            await openai.user("Thursday")
            await openai.delegate()
            await openai.user("Friday")
            async for event in stream:
                if isinstance(event, SpeechDeltaEvent) and "Friday" in event.text:
                    break
        assert not model.requests
        assert stream.transcript[-1].text == "Thursday Friday"
        await session.run("Which day?")
    [request] = model.requests
    assert _user_texts(request) == ["Voice transcript:\nuser: Thursday Friday", "Which day?"]


async def test_a_store_receives_the_utterances(simulated):
    openai, client = simulated
    store = CommitRecorder()
    agent = Agent(model=ScriptedModel(["Booked."]))

    async with agent.session(store=store) as session:
        async with VoiceAgent(agent, client=client).stream("offer", session=session):
            await openai.user("Book Thursday")
            await openai.delegate()
            await openai.spoken()
            await openai.voice("It is booked")
            await openai.user("Thanks")
        await session.flush()

    events = [event for commit in store.commits for event in commit.events]
    assert [event.text for event in events if isinstance(event, SpeechEvent)] == [
        "Book Thursday",
        "It is booked",
        "Thanks",
    ]


async def test_leaving_the_stream_ends_the_conversation(simulated):
    openai, client = simulated

    async with VoiceAgent(Agent(model=ScriptedModel([])), client=client).stream("offer") as stream:
        await openai.user("Hello")
        await _collect(stream, SpeechDeltaEvent)
    result = await stream.result()
    rest = [event async for event in stream]
    command = await openai.commands.get()

    assert result.reason is VoiceEndReason.CLOSE_REQUESTED
    assert [event.text for event in result.transcript] == ["Hello"]
    assert rest == list(result.transcript)
    assert command["type"] == "session.close"
    assert openai.closed_over_http == []


async def test_captions_of_a_slow_reader_are_merged(simulated):
    openai, client = simulated
    words = "one two three four five six seven eight"
    voice = VoiceAgent(Agent(model=ScriptedModel([])), client=client)

    async with voice.stream("offer", buffer_size=3) as stream:
        await openai.user(words)
        await openai.end()
        await stream.result()
        caption, utterance = [event async for event in stream]

    assert (type(caption), caption.text) == (SpeechDeltaEvent, f" {words}")
    assert (type(utterance), utterance.text) == (SpeechEvent, words)
    assert caption.utterance_id == utterance.utterance_id
    assert (caption.start_ms, caption.end_ms) == (utterance.start_ms, utterance.end_ms)


async def test_a_dropped_connection_resumes_without_repeating_the_transcript(simulated):
    openai, client = simulated
    model = ScriptedModel(["Booked."])

    async with VoiceAgent(Agent(model=model), client=client).stream("offer") as stream:
        await openai.user("Book")
        await _collect(stream, SpeechDeltaEvent)
        await openai.drop()
        await openai.replay()
        await openai.user("Thursday")
        await openai.delegate()
        answer = await openai.spoken()
        transcript = [event.text for event in stream.transcript]

    assert answer == "Booked."
    assert transcript == ["Book Thursday"]
    assert _user_texts(model.requests[0]) == ["Book Thursday"]


async def test_reattaching_skips_the_submitted_request_and_its_words(simulated):
    openai, client = simulated
    model = ScriptedModel([call(Calendar.book, day="Thursday"), "Booked.", "Friday is free."])
    agent = Agent(
        model=model,
        approvals=Approvals(rules=ApprovalRules(allow=[Calendar.book])),
        plugins=[Calendar()],
    )
    voice = VoiceAgent(agent, client=client)
    async with voice.attach("live_same") as first:
        await openai.user("Book Thursday")
        previous = await openai.delegate()
        answer = await openai.spoken()
        assert answer == "Booked."
        await first.session.wait_until_idle()

    raw: list[bytes] = []
    async with voice.attach("live_same", on_raw=raw.append) as second:
        await openai.replay()
        await openai.send(
            "session.delegation.created",
            delegation={"id": previous, "type": "delegation", "target": "client"},
            offset_ms=openai.time_ms,
        )
        await openai.user("Check Friday")
        current = await openai.delegate()
        reply = await openai.commands.get()
        assert reply["delegation_id"] == current
        assert reply["content"] == "Friday is free."
        await openai.end()
        events = [event async for event in second]
    assert b"Book" in raw[0]
    assert [event.delegation_id for event in events if isinstance(event, DelegationEvent)] == [
        current
    ]
    assert _user_texts(model.requests[-1]) == ["Check Friday"]
    assert [part.text for part in second.transcript] == ["Check Friday"]


async def test_a_detach_before_submission_leaves_the_request_replayable(simulated):
    openai, client = simulated
    model = ScriptedModel(["Noted.", "Noted again."])
    voice = VoiceAgent(Agent(model=model), client=client)
    async with voice.attach("live_a") as first:
        await openai.user("Remember this")
        await openai.delegate()
        await _collect(first, DelegationEvent)
    assert not model.requests
    for session_id in ("live_a", "live_b"):
        async with voice.attach(session_id) as attached:
            await openai.replay()
            await openai.spoken()
            await attached.session.wait_until_idle()
    assert [_user_texts(request) for request in model.requests] == [
        ["Remember this"],
        ["Remember this"],
    ]


async def test_detaching_during_an_inbox_hook_keeps_the_accepted_request(simulated):
    openai, client = simulated
    committed = asyncio.Event()
    release = asyncio.Event()

    class PauseAfterCommit(Plugin):
        @hook(InboxAddedEvent)
        async def added(self, event: InboxAddedEvent) -> None:
            if event.message.text == "Book Thursday":
                committed.set()
                await asyncio.wait_for(release.wait(), _DEADLINE_SECONDS)

    model = ScriptedModel(["Booked."])
    agent = Agent(model=model, plugins=[PauseAfterCommit()])
    voice = VoiceAgent(agent, client=client)
    async with agent.session() as session:
        async with voice.attach("live_same", session=session):
            await openai.user("Book Thursday")
            await openai.delegate()
            await asyncio.wait_for(committed.wait(), _DEADLINE_SECONDS)
        release.set()
        await session.wait_until_idle()
        async with voice.attach("live_same", session=session) as second:
            await openai.replay()
            await openai.end()
            events = [event async for event in second]
    assert not any(isinstance(event, DelegationEvent) for event in events)
    assert second.transcript == ()
    assert len(model.requests) == 1


async def test_one_voice_agent_cannot_drive_the_same_live_call_twice(simulated):
    openai, client = simulated
    voice = VoiceAgent(Agent(model=ScriptedModel([])), client=client)
    async with voice.attach("live_call"):
        with pytest.raises(SessionStateError, match="Live session"):
            async with voice.attach("live_call"):
                pytest.fail("A second attachment could submit the same work")
    assert openai.paths == ["/v1/live/sessions/live_call/attach"]


async def test_controls_and_receipts_follow_the_session_across_reconnects(simulated):
    openai, client = simulated
    voice = VoiceAgent(Agent(model=ScriptedModel([])), client=client)
    async with voice.stream("offer") as stream:
        channel = stream.live.instructions
        pending = await channel.append("Use formal address.")
        initial = await openai.commands.get()
        await openai.drop()
        await openai.connected.wait()
        await openai.send(
            "session.instructions.appended",
            client_event_id=initial["event_id"],
            start_ms=1,
            end_ms=2,
        )
        confirmed = await pending.wait(timeout_seconds=_DEADLINE_SECONDS)
        assert confirmed.client_event_id == pending.event_id
        current = await channel.append("Speak slowly.")
        sent = await openai.commands.get()
        assert sent["event_id"] == current.event_id
        assert sent["content"] == "Speak slowly."
        assert openai.commands.empty()


async def test_a_lost_connection_ends_the_conversation_with_an_error(simulated, monkeypatch):
    openai, client = simulated
    unreachable = Unreachable()
    monkeypatch.setattr(client.live.sideband, "connect", unreachable.connect)

    agent = VoiceAgent(Agent(model=ScriptedModel([])), client=client)
    with advancing_clock() as clock:
        async with agent.stream("offer") as stream:
            for delay_seconds in (0, 0.25, 0.5, 1, 2, 4):
                await clock.advance(delay_seconds)
            with pytest.raises(ProviderUnavailable, match="lost"):
                await anext(stream)
            with pytest.raises(ProviderUnavailable, match="lost"):
                await stream.result()

    assert unreachable.attempts == 6
    assert openai.closed_over_http == ["/v1/live/sessions/live_1/hangup"]


async def test_leaving_before_the_connection_stands_closes_over_http(simulated, monkeypatch):
    openai, client = simulated
    monkeypatch.setattr(client.live.sideband, "connect", Unreachable().connect)

    async with VoiceAgent(Agent(model=ScriptedModel([])), client=client).stream("offer") as stream:
        assert stream.sdp_answer == "answer to offer"
    result = await stream.result()

    assert result.reason is VoiceEndReason.CLOSE_REQUESTED
    assert result.closed is None
    assert openai.closed_over_http == ["/v1/live/sessions/live_1/hangup"]


@pytest.mark.parametrize(
    ("status", "error"),
    [
        pytest.param(401, AuthError, id="denied"),
        pytest.param(400, InvalidRequest, id="rejected"),
        pytest.param(503, ProviderUnavailable, id="unavailable"),
    ],
)
async def test_a_conversation_that_cannot_start_raises_a_provider_error(simulated, status, error):
    openai, client = simulated
    openai.create_status = status

    with pytest.raises(error, match="Could not start the voice conversation") as raised:
        async with VoiceAgent(Agent(model=ScriptedModel([])), client=client).stream("offer"):
            pytest.fail("The conversation must not start")

    assert raised.value.status_code == status


async def test_a_session_has_one_voice_conversation_at_a_time(simulated):
    agent = Agent(model=ScriptedModel([]))
    voice = VoiceAgent(agent, client=simulated.client)

    async with agent.session() as session, voice.stream("offer", session=session):
        with pytest.raises(SessionStateError, match="already has a voice conversation"):
            async with voice.stream("offer", session=session):
                pytest.fail("The second conversation must not start")


async def test_a_long_answer_is_spoken_in_parts(simulated):
    openai, client = simulated
    answer = " ".join(f"Sentence number {index} is spoken." for index in range(60))

    async with VoiceAgent(Agent(model=ScriptedModel([answer])), client=client).stream("offer"):
        await openai.user("Tell me everything")
        await openai.delegate()
        first = await openai.spoken()
        second = await openai.spoken()

    assert f"{first} {second}" == answer
    assert max(len(first), len(second)) <= 1_000


async def test_a_stream_reports_every_turn_and_plugins_see_the_speech(simulated):
    openai, client = simulated
    recorded: list[str] = []

    class Minutes(Plugin):
        @hook(SpeechEvent)
        def write(self, event: SpeechEvent) -> None:
            recorded.append(event.text)

    agent = Agent(model=ScriptedModel(["One.", "Two."]), plugins=[Minutes()])
    voice = VoiceAgent(agent, client=client)

    async with voice.stream("offer") as stream:
        for question in ("First", "Second"):
            await openai.user(question)
            await openai.delegate()
            await openai.spoken()
            await stream.session.wait_until_idle()
        await openai.end()
        events = [event async for event in stream]

    assert recorded == ["First", "Second"]
    assert [event.text for event in events if isinstance(event, TextDeltaEvent)] == ["One.", "Two."]
    assert [event.status for event in events if isinstance(event, SessionStatusChangedEvent)] == [
        SessionStatus.RUNNING,
        SessionStatus.IDLE,
        SessionStatus.RUNNING,
        SessionStatus.IDLE,
    ]


@pytest.mark.parametrize(
    ("options", "message"),
    [
        pytest.param({"model": "gpt-live-1.1"}, "sets these options itself: model", id="owned"),
        pytest.param({"delegation": {"type": "responses"}}, "delegation.type", id="delegation"),
        pytest.param(
            {"client": {"data_channel": {"allowed_client_events": "some"}}},
            "client.data_channel.allowed_client_events",
            id="browser-events",
        ),
    ],
)
def test_invalid_options_fail_before_the_start(options, message):
    with pytest.raises(ConfigError, match=message):
        VoiceAgent(Agent(model=ScriptedModel([])), provider_options=options)


def test_voices_include_every_voice_of_the_client():
    voices = set(get_args(BuiltInVoice))

    assert voices <= set(Voice)


async def test_other_voices_and_models_are_plain_strings(simulated):
    openai, client = simulated
    agent = Agent(model=ScriptedModel([]))

    async with VoiceAgent(agent, model="gpt-live-9", voice="nova", client=client).stream("offer"):
        session = openai.session

    assert (session["model"], session["audio"]) == ("gpt-live-9", {"output": {"voice": "nova"}})


async def test_a_missing_api_key_is_a_configuration_error(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    with pytest.raises(ConfigError, match="OPENAI_API_KEY"):
        async with VoiceAgent(Agent(model=ScriptedModel([]))).stream("offer"):
            pytest.fail("The conversation must not start")
