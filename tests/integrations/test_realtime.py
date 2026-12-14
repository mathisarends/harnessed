import asyncio
import itertools
from collections.abc import AsyncGenerator, AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from typing import NamedTuple

import pytest

pytest.importorskip("pydantic_ai.realtime")

from pydantic_ai import RequestUsage
from pydantic_ai.messages import ModelMessage, RealtimeInputSpeechStartEvent
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.realtime import RealtimeModel, RealtimeModelSettings
from pydantic_ai.realtime.codec import (
    AudioDelta,
    CancelResponse,
    CreateResponse,
    InputTranscript,
    OutputTranscript,
    RealtimeConnection,
    RealtimeInput,
    SessionUsage,
    ToolCall,
    ToolCallCancelled,
    ToolResult,
)
from pydantic_ai.realtime.lifecycle import (
    RealtimeFrame,
    ResponseEnded,
    ResponseStarted,
    UserTurnClosed,
    UserTurnEnded,
    UserTurnStarted,
)

from harnessed import Agent, Plugin, Session, hook, tool
from harnessed.errors import ConfigError, ProviderError
from harnessed.events import Turn, TurnOutcome
from harnessed.hooks import PrepareRequest, PreStep, StepDecision
from harnessed.integrations.realtime import RealtimeLoop, SpeechStartedEvent
from harnessed.models import Message, Role, ToolRequirement, UserMessage
from harnessed.models.pydantic_ai import PydanticAIRealtime
from harnessed.testing import ScriptedModel

WAIT_SECONDS = 5.0
SPOKEN_AUDIO = b"\x01\x02"


@dataclass(frozen=True)
class ScriptedReply:
    """One scripted provider response: its transcript and the tools it calls."""

    text: str = ""
    calls: tuple[str, ...] = ()
    continues: bool = False
    withdraw: bool = False


class Seed(NamedTuple):
    messages: Sequence[ModelMessage]
    parameters: ModelRequestParameters


class ScriptedConnection(RealtimeConnection):
    """Answer every request for a response with the provider's next scripted reply.

    Like the OpenAI connection, it asks for one response once every call of a
    response has its result, and replies to a spoken turn on its own.
    """

    def __init__(self, provider: "ScriptedRealtime") -> None:
        self.provider = provider
        self.sent: list[RealtimeInput] = []
        self._frames: asyncio.Queue[RealtimeFrame | None] = asyncio.Queue()
        self._outstanding: set[str] = set()
        self._results: list[int] = []
        self._speaking: str | None = None
        self._ids = itertools.count()
        self.finished = asyncio.Event()

    async def send(self, content: RealtimeInput) -> None:
        index = len(self.sent)
        self.sent.append(content)
        match content:
            case str() | CreateResponse():
                self.respond((index,))
            case ToolResult(tool_call_id=call_id):
                self._outstanding.discard(call_id)
                self._results.append(index)
                if not self._outstanding:
                    answers = tuple(self._results)
                    self._results.clear()
                    if self._speaking is not None:
                        end = ResponseEnded(response_id=self._speaking, status="completed")
                        self._frames.put_nowait([end])
                        self._speaking = None
                    self.respond(answers)

    async def frames(self) -> AsyncIterator[RealtimeFrame]:
        while (frame := await self._frames.get()) is not None:
            yield frame
        self.finished.set()

    def close(self) -> None:
        self._frames.put_nowait(None)

    def speak(self, *pieces: str, turn: str) -> None:
        """Say the pieces as one spoken turn; the reply starts before its transcript ends."""
        self._frames.put_nowait(
            [RealtimeInputSpeechStartEvent(item_id=turn), UserTurnStarted(turn_id=turn)]
        )
        self.respond((), turn=turn)
        frame: RealtimeFrame = [InputTranscript(piece, item_id=turn) for piece in pieces]
        frame.append(InputTranscript("".join(pieces), is_final=True, item_id=turn))
        frame.append(UserTurnClosed(turn_id=turn))
        self._frames.put_nowait(frame)

    def late_transcript(self) -> None:
        self.respond(())
        self._frames.put_nowait(
            [
                UserTurnStarted(turn_id="late"),
                UserTurnEnded(turn_id="late", before_response="response-0"),
                InputTranscript("Hello", is_final=True),
                UserTurnClosed(turn_id="late"),
            ]
        )

    def respond(self, answers: tuple[int, ...], *, turn: str | None = None) -> None:
        reply = self.provider.replies.pop(0)
        response = f"response-{next(self._ids)}"
        frame: RealtimeFrame = [
            ResponseStarted(response_id=response, answers=answers, user_turn_id=turn),
            AudioDelta(SPOKEN_AUDIO, response_id=response),
        ]
        words = reply.text.split(" ")
        for index, word in enumerate(words):
            delta = word if index == 0 else f" {word}"
            frame.append(OutputTranscript(delta, item_id="item", response_id=response))
        frame.append(
            OutputTranscript(reply.text, is_final=True, item_id="item", response_id=response)
        )
        for name in reply.calls:
            call_id = f"{response}-{name}"
            self._outstanding.add(call_id)
            frame.append(
                ToolCall(
                    call_id,
                    tool_name=name,
                    args="{}",
                    response_id=response,
                    response_continues=reply.continues,
                    response_usage_follows=self.provider.inferred,
                )
            )
        if reply.withdraw:
            frame.append(ToolCallCancelled(list(self._outstanding)))
        usage = RequestUsage(input_tokens=10, output_tokens=5)
        frame.append(SessionUsage(usage, provider_response_id=response))
        if reply.calls and (reply.continues or self.provider.inferred) and not reply.withdraw:
            self._speaking = response
        else:
            frame.append(ResponseEnded(response_id=response, status="completed"))
        self._frames.put_nowait(frame)


class ScriptedRealtime(RealtimeModel):
    def __init__(self, replies: Sequence[ScriptedReply], *, inferred: bool = False) -> None:
        super().__init__(
            profile={"supports_interruption": True, "synthesizes_turn_boundary": inferred}
        )
        self.inferred = inferred
        self.replies = list(replies)
        self.connections: list[ScriptedConnection] = []
        self.seeds: list[Seed] = []

    @property
    def model_name(self) -> str:
        return "scripted-realtime"

    @property
    def system(self) -> str:
        return "scripted"

    @asynccontextmanager
    async def connect(
        self,
        *,
        messages: Sequence[ModelMessage],
        model_settings: RealtimeModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> AsyncGenerator[ScriptedConnection]:
        self.seeds.append(Seed(messages, model_request_parameters))
        connection = ScriptedConnection(self)
        self.connections.append(connection)
        try:
            yield connection
        finally:
            connection.close()


class Clock(Plugin):
    @tool(readonly=True)
    async def now(self) -> str:
        """Tell the time."""
        return "12:00"


class Weather(Plugin):
    def instructions(self) -> str:
        return "Mention the forecast."

    @tool(readonly=True)
    async def forecast(self) -> str:
        """Tell the weather."""
        return "Sunny"


def realtime_agent(provider: ScriptedRealtime, *plugins: Plugin) -> Agent:
    loop = RealtimeLoop(PydanticAIRealtime(provider))
    return Agent(loop=loop, instructions="Answer briefly.", plugins=plugins)


def transcript(messages: Sequence[Message]) -> list[tuple[Role, str]]:
    return [(message.role, message.text) for message in messages if message.role != Role.SYSTEM]


async def first[E](session: Session, kind: type[E]) -> E:
    async for event in session.subscribe(transient=True):
        if isinstance(event, kind):
            return event
    raise AssertionError(f"The session closed before {kind.__name__}")


async def test_a_text_turn_is_answered_by_the_providers_reply():
    provider = ScriptedRealtime([ScriptedReply("Hello there.")])
    async with realtime_agent(provider).session() as session:
        result = await session.run("Hi")

    assert result.text == "Hello there."
    assert result.usage.input_tokens == 10
    assert provider.connections[0].sent == ["Hi"]
    seed = provider.seeds[0]
    assert seed.messages == []
    instructions = [part.content for part in seed.parameters.instruction_parts or ()]
    assert len(instructions) == 1 and "Answer briefly." in instructions[0]


async def test_tool_calls_run_through_the_session_and_their_results_go_back():
    provider = ScriptedRealtime([ScriptedReply(calls=("now",)), ScriptedReply("It is noon.")])
    async with realtime_agent(provider, Clock()).session() as session:
        result = await session.run("What time is it?")
        messages = session.messages

    assert result.text == "It is noon."
    first_sent, result_sent = provider.connections[0].sent
    assert first_sent == "What time is it?"
    assert isinstance(result_sent, ToolResult) and "12:00" in result_sent.output
    assert [message.role for message in messages[1:]] == [
        Role.USER,
        Role.ASSISTANT,
        Role.TOOL,
        Role.ASSISTANT,
    ]
    assert "now" in {tool.name for tool in provider.seeds[0].parameters.function_tools}


async def test_a_spoken_turn_records_its_transcript_and_the_spoken_reply():
    provider = ScriptedRealtime([ScriptedReply("Es ist zwölf.")])
    async with realtime_agent(provider).session() as session:
        realtime = session.plugin(RealtimeLoop)
        audio = realtime.audio()
        started = asyncio.create_task(first(session, SpeechStartedEvent))
        ended = asyncio.create_task(first(session, Turn.EndedEvent))
        await asyncio.sleep(0)
        await realtime.send_audio(b"\x00\x00")
        provider.connections[0].speak("Wie spät ", "ist es?", turn="turn-1")
        async with asyncio.timeout(WAIT_SECONDS):
            await started
            assert await anext(audio) == SPOKEN_AUDIO
            await ended
            await session.wait_until_idle()
        messages = session.messages

    assert transcript(messages) == [
        (Role.USER, "Wie spät ist es?"),
        (Role.ASSISTANT, "Es ist zwölf."),
    ]
    sent = provider.connections[0].sent
    assert len(provider.connections) == 1
    assert [type(content).__name__ for content in sent] == ["BinaryAudio"]


async def test_new_instructions_and_tools_open_a_conversation_seeded_with_history():
    provider = ScriptedRealtime([ScriptedReply("Hello."), ScriptedReply("Sunny today.")])
    async with realtime_agent(provider).session() as session:
        await session.run("Hi")
        await session.mount(Weather())
        result = await session.run("And the weather?")

    assert result.text == "Sunny today."
    assert len(provider.connections) == 2
    assert provider.connections[1].sent == ["And the weather?"]
    seeded = provider.seeds[1]
    assert [message.kind for message in seeded.messages] == ["request", "response"]
    assert "forecast" in {tool.name for tool in seeded.parameters.function_tools}
    instructions = [part.content for part in seeded.parameters.instruction_parts or ()]
    assert "Mention the forecast." in instructions[0]


async def test_a_conversation_that_holds_the_history_is_reused():
    provider = ScriptedRealtime([ScriptedReply("One."), ScriptedReply("Two.")])
    async with realtime_agent(provider).session() as session:
        await session.run("First")
        await session.run("Second")

    assert len(provider.connections) == 1
    assert provider.connections[0].sent == ["First", "Second"]


async def test_a_lost_connection_is_replaced_on_the_next_step():
    provider = ScriptedRealtime([ScriptedReply("One."), ScriptedReply("Two.")])
    async with realtime_agent(provider).session() as session:
        await session.run("First")
        provider.connections[0].close()
        async with asyncio.timeout(WAIT_SECONDS):
            await provider.connections[0].finished.wait()
        assert not session.plugin(RealtimeLoop).connected
        result = await session.run("Second")

    assert result.text == "Two."
    assert provider.connections[1].sent == ["Second"]
    assert [message.kind for message in provider.seeds[1].messages] == ["request", "response"]


async def test_an_interruption_cancels_the_reply_and_drops_its_unread_audio():
    provider = ScriptedRealtime([ScriptedReply("A long story.")])
    async with realtime_agent(provider).session() as session:
        realtime = session.plugin(RealtimeLoop)
        audio = realtime.audio()
        await session.run("Tell me a story")
        await realtime.interrupt()
        with pytest.raises(ConfigError, match="truncate"):
            await realtime.interrupt(played_ms=300)
        sent = provider.connections[0].sent
    async with asyncio.timeout(WAIT_SECONDS):
        unread = [chunk async for chunk in audio]

    assert isinstance(sent[-1], CancelResponse)
    assert unread == []


@pytest.mark.parametrize("inferred", [False, True], ids=["gemini-nonblocking", "live-delegation"])
async def test_batch_is_answered_while_provider_waits_to_end_its_reply(*, inferred: bool):
    calls = ScriptedReply("Checking.", calls=("now", "forecast"), continues=not inferred)
    provider = ScriptedRealtime([calls, ScriptedReply("Sunny at noon.")], inferred=inferred)
    agent = realtime_agent(provider, Clock(), Weather())
    async with asyncio.timeout(WAIT_SECONDS), agent.session() as session:
        result = await session.run("Forecast and time?")
    assert result.text == "Sunny at noon."
    sent = provider.connections[0].sent
    assert {item.tool_call_id for item in sent if isinstance(item, ToolResult)} == {
        "response-0-now",
        "response-0-forecast",
    }
    assert len(sent) == 3


async def test_provider_can_retract_a_call_before_dispatch():
    provider = ScriptedRealtime([ScriptedReply("Never mind.", calls=("now",), withdraw=True)])
    async with (
        asyncio.timeout(WAIT_SECONDS),
        realtime_agent(provider, Clock()).session() as session,
    ):
        result = await session.run("Time?")
        assert all(m.role != Role.TOOL for m in session.messages)
    assert result.text == "Never mind."
    assert provider.connections[0].sent == ["Time?"]


async def test_gemini_late_transcript_claims_an_already_finished_answer():
    provider = ScriptedRealtime([ScriptedReply("Hey.")])
    async with asyncio.timeout(WAIT_SECONDS), realtime_agent(provider).session() as session:
        live = session.plugin(RealtimeLoop)
        await live.send_audio(bytes(960))
        ended = asyncio.create_task(first(session, Turn.EndedEvent))
        await asyncio.sleep(0)
        provider.connections[0].late_transcript()
        await ended
        assert transcript(session.messages) == [(Role.USER, "Hello"), (Role.ASSISTANT, "Hey.")]
    assert len(provider.connections[0].sent) == 1


async def test_always_plays_only_the_solicited_answer_to_a_spoken_request():
    provider = ScriptedRealtime([ScriptedReply("Premature"), ScriptedReply("Verified")])
    backend = ScriptedModel(["Verified"])
    loop = RealtimeLoop(PydanticAIRealtime(provider), delegate_to=backend, mode="always")
    async with asyncio.timeout(WAIT_SECONDS), Agent(loop=loop).session() as session:
        live = session.plugin(RealtimeLoop)
        audio = live.audio()
        await live.send_audio(bytes(960))
        ended = asyncio.create_task(first(session, Turn.EndedEvent))
        await asyncio.sleep(0)
        provider.connections[0].speak("A question", turn="turn-1")
        await ended
        assert session.messages[-1].text == "Verified"
    async with asyncio.timeout(WAIT_SECONDS):
        played = [chunk async for chunk in audio]
    assert played == [SPOKEN_AUDIO]
    assert len(provider.connections) == 1
    assert provider.connections[0].sent[1:] == ["Verified"]
    assert not provider.seeds[0].parameters.function_tools
    assert "A question" in [m.text for m in backend.requests[0].messages]


async def test_rejected_transcript_discards_early_audio_and_disconnects_its_history():
    class Decline(Plugin):
        @hook(PreStep)
        def decline(self, _event, _next):
            return StepDecision.reject()

    provider = ScriptedRealtime([ScriptedReply("Premature")])
    async with asyncio.timeout(WAIT_SECONDS):
        async with realtime_agent(provider, Decline()).session() as session:
            live = session.plugin(RealtimeLoop)
            output = live.audio()
            await live.send_audio(bytes(960))
            ended = asyncio.create_task(first(session, Turn.EndedEvent))
            await asyncio.sleep(0)
            provider.connections[0].speak("A question", turn="denied")
            event = await ended
            assert event.reason == TurnOutcome.REJECTED
            await session.wait_until_idle()
            assert not live.connected
        played = [chunk async for chunk in output]
    assert played == []


async def test_a_realtime_step_excludes_tools_when_the_hook_requests_no_tool():
    class Disable(Plugin):
        @hook(PrepareRequest)
        async def disable(self, _event, next_):
            request = await next_()
            return replace(request, tool_requirement=ToolRequirement.no_tool())

    provider = ScriptedRealtime([ScriptedReply(calls=("now",))])
    async with (
        asyncio.timeout(WAIT_SECONDS),
        realtime_agent(provider, Clock(), Disable()).session() as session,
    ):
        with pytest.raises(ProviderError, match="admitted catalog"):
            await session.run("No tools")
    assert not provider.seeds[0].parameters.function_tools
    assert provider.connections[0].sent == ["No tools"]


async def test_always_uses_the_prepared_fork_and_records_only_one_voice_request():
    class Sanitize(Plugin):
        @hook(PrepareRequest)
        async def sanitize(self, event, next_):
            request = await next_()
            if event.step == 1:
                return replace(request, messages=(UserMessage("redacted"),))
            return request

    provider = ScriptedRealtime([ScriptedReply("verified")])
    backend = ScriptedModel(["verified"])
    loop = RealtimeLoop(PydanticAIRealtime(provider), delegate_to=backend, mode="always")
    async with (
        asyncio.timeout(WAIT_SECONDS),
        Agent(loop=loop, plugins=[Sanitize()]).session() as session,
    ):
        result = await session.run("confidential")
        assert session.model_request_count == 1
        assert result.text == "verified"
    assert backend.requests[0].messages[0].text == "redacted"
    assert "confidential" not in repr(backend.requests)
    assert provider.connections[0].sent == ["verified"]
