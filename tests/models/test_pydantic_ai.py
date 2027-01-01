import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext
from dataclasses import replace
from itertools import pairwise
from typing import NamedTuple

import pytest

from harnessed.events import TurnOutcome
from harnessed.models import (
    AssistantMessage,
    AssistantTextPart,
    GenerationSettings,
    ImageDetail,
    ModelAttemptOutcome,
    TextPartRef,
    TextPurpose,
    ToolCall,
    ToolMessage,
    UserMessage,
)
from tests._anthropic import claude
from tests._audit import Audit, AuditProjection, roundtrip
from tests._coordination import release_on_exit
from tests._events import read_through_first_preview, record_events

pytest.importorskip("pydantic_ai")

from pydantic_ai import RequestUsage, direct, messages as native
from pydantic_ai.models.function import DeltaThinkingPart, DeltaToolCall, FunctionModel

from harnessed import (
    Agent,
    Compaction,
    Context,
    Plugin,
    ServerSideCompaction,
    events,
    tool,
)
from harnessed.errors import (
    AuthError,
    ConfigError,
    ContextBudgetExceeded,
    InvalidRequest,
    ProviderUnavailable,
    RateLimited,
)
from harnessed.events import ModelUsageRecordedEvent
from harnessed.models import (
    ImagePart,
    ModelRequest,
    StopReason,
    SystemMessage,
    TextPart,
    ToolArgumentsMode,
    ToolDefinition,
    ToolKind,
    ToolStatus,
)
from harnessed.models.pydantic_ai import PydanticAIModel
from harnessed.plugins import Subagents, ToolSearch
from harnessed.sessions import SessionState
from harnessed.testing import ScriptedModel
from tests._skills import SKILL_TOOLS

_STREAM_TIMEOUT_SECONDS = 5


async def test_agent_resolves_named_compaction_model_independently_of_turn_model():
    context = Context(
        compaction=Compaction(model="test", trigger=lambda _: False, keep_last_steps=1)
    )
    async with Agent(
        model=ScriptedModel(["first", "second"]), context=context
    ).session() as session:
        await session.run("Old history. " * 500)
        await session.run("Retained input")
        applied = await session.compact()
        assert applied is not None
        assert applied.summary == "success (no tool calls)"


def _stream_model(monkeypatch: pytest.MonkeyPatch, stream: object) -> PydanticAIModel:
    @asynccontextmanager
    async def open_stream(*args: object, **kwargs: object) -> AsyncIterator[object]:
        yield stream

    monkeypatch.setattr(direct, "model_request_stream", open_stream)
    return PydanticAIModel(FunctionModel(lambda messages, info: native.ModelResponse([])))


async def request_triage(*, native_output: bool):
    from pydantic import BaseModel
    from pydantic_ai import ModelProfile

    class Triage(BaseModel):
        severity: int

    seen = []

    async def stream(messages, info):
        seen.append(info.model_request_parameters)
        text = '{"severity":' if len(seen) == 1 else '{"severity":2}'
        if native_output:
            yield text
        else:
            yield {0: DeltaToolCall("final_answer", text, tool_call_id=f"answer-{len(seen)}")}

    provider = FunctionModel(
        stream_function=stream, profile=ModelProfile(supports_json_schema_output=native_output)
    )
    result = await Agent(model=PydanticAIModel(provider)).run("Triage", output=Triage)
    assert result.output.severity == 2 and len(seen) == 2 and result.tool_calls == ()
    return seen[0]


async def test_response_contracts_use_native_schema_and_repair_invalid_json():
    parameters = await request_triage(native_output=True)
    assert parameters.output_mode == "native"
    assert parameters.output_object.json_schema["properties"]["severity"]["type"] == "integer"
    assert parameters.output_tools == []


async def test_response_contracts_use_output_tools_and_repair_invalid_json():
    parameters = await request_triage(native_output=False)
    assert parameters.output_mode == "tool"
    assert parameters.allow_text_output is False
    assert [tool.name for tool in parameters.output_tools] == ["final_answer"]
    assert [tool.name for tool in parameters.function_tools] == sorted(SKILL_TOOLS)


class Calculator(Plugin):
    @tool(readonly=True)
    async def add(self, a: int, b: int) -> int:
        return a + b


async def test_direct_stream_preserves_thinking_signature_tools_and_replay_state():
    received = []

    async def stream(messages, info):
        received.append(messages)
        if len(received) == 1:
            yield {0: DeltaThinkingPart(content="plan", signature="opaque-signature")}
            yield {1: DeltaToolCall("add", '{"a":1,"b":2}', tool_call_id="call")}
        else:
            yield "3"

    model = PydanticAIModel(FunctionModel(stream_function=stream), context_window=12_000)
    async with Agent(model=model, plugins=[Calculator()]).session() as session:
        session_audit = Audit(session)
        result = await session.run("Add")
        assert result.text == "3" and result.tool_calls[0][1].content == "3"
        replay = AuditProjection([roundtrip(event) for event in session_audit.events])
        assert replay.messages == session.messages
        thinking = next(
            part
            for message in received[1]
            if isinstance(message, native.ModelResponse)
            for part in message.parts
            if isinstance(part, native.ThinkingPart)
        )
        assert thinking.content == "plan" and thinking.signature == "opaque-signature"
        assert model.info.context_window == 12_000


async def test_native_tool_argument_previews_arrive_while_the_provider_is_still_generating():
    release = asyncio.Event()
    effects = []

    class Tools(Plugin):
        @tool(readonly=True)
        async def add(self, a: int, b: int) -> int:
            effects.append((a, b))
            return a + b

    async def chunks(messages, info):
        if any(isinstance(m, native.ModelResponse) for m in messages):
            yield "done"
            return
        yield {0: DeltaToolCall("add", '{"a":', tool_call_id="call")}
        await release.wait()
        yield {0: DeltaToolCall(json_args='1,"b":2}')}

    app = Agent(model=PydanticAIModel(FunctionModel(stream_function=chunks)), plugins=[Tools()])
    async with app.session() as session:
        async with asyncio.timeout(_STREAM_TIMEOUT_SECONDS), session.stream("add") as stream:
            with release_on_exit(release):
                notifications = await read_through_first_preview(stream)
                assert effects == [] and not stream.done()
            notifications += [event async for event in stream]
        start = next(
            e for e in notifications if isinstance(e, events.ToolCallGenerationStartedEvent)
        )
        deltas = [e.delta for e in notifications if isinstance(e, events.ToolArgumentsDeltaEvent)]
        assert start.call.name == "add" and start.call.call_id == "call"
        assert [delta.arguments for delta in deltas] == ['{"a":', '1,"b":2}']
        assert effects == [(1, 2)]
        assert notifications[-1].result.text == "done"


async def test_native_part_end_starts_read_while_following_part_streams():
    started = asyncio.Event()
    seen = []

    class Reader(Plugin):
        @tool(readonly=True, parallel=True)
        async def lookup(self, number: int) -> str:
            seen.append(number)
            started.set()
            return str(number)

    async def stream(messages, info):
        if started.is_set():
            yield "done"
            return
        yield {0: DeltaToolCall("lookup", '{"number":1}', tool_call_id="first")}
        yield {1: DeltaToolCall("lookup", '{"number":', tool_call_id="second")}
        await started.wait()
        yield {1: DeltaToolCall(json_args="2}")}

    model = PydanticAIModel(FunctionModel(stream_function=stream))
    async with asyncio.timeout(5):
        result = await Agent(model=model, plugins=[Reader()]).run("go")
    assert result.text == "done"
    assert seen == [1, 2]


async def test_interleaved_native_calls_keep_part_indices_names_and_updated_ids():
    async def chunks(messages, info):
        yield {0: DeltaToolCall(json_args='{"a":', tool_call_id="first")}
        yield {1: DeltaToolCall("ad", '{"a":2', tool_call_id="early")}
        yield {0: DeltaToolCall("add", '1,"b":2}')}
        yield {1: DeltaToolCall("d", ',"b":3}', tool_call_id="late")}

    model = PydanticAIModel(FunctionModel(stream_function=chunks))
    async with model.stream(ModelRequest((UserMessage("add"),))) as stream:
        chunks = [chunk async for chunk in stream]
        response = stream.response()
    assert [c.tool_call_start.index for c in chunks if c.tool_call_start] == [1, 0]
    deltas = [c.tool_call_delta for c in chunks if c.tool_call_delta]
    assert "".join(d.arguments for d in deltas if d.index == 0) == '{"a":1,"b":2}'
    assert "".join(d.arguments for d in deltas if d.index == 1) == '{"a":2,"b":3}'
    assert deltas[-1].name == "add" and deltas[-1].call_id == "late"
    assert [call.id for call in response.message.tool_calls] == ["first", "late"]
    assert [c.tool_call for c in chunks if c.tool_call] == list(response.message.tool_calls)


async def test_native_object_argument_patches_and_part_replacements_emit_snapshots(monkeypatch):

    native_events = [
        native.PartStartEvent(index=0, part=native.ToolCallPart("work", {"a": 1}, "early")),
        native.PartDeltaEvent(index=0, delta=native.ToolCallPartDelta(args_delta={"b": 2})),
        native.PartStartEvent(index=0, part=native.ToolCallPart("work", {"a": 3}, "replacement")),
        native.PartDeltaEvent(index=0, delta=native.ToolCallPartDelta(args_delta={"b": 4})),
    ]

    class NativeStream:
        def __init__(self):
            self.parts = []

        async def __aiter__(self):
            for event in native_events:
                if isinstance(event, native.PartStartEvent):
                    self.parts[:] = [event.part]
                else:
                    self.parts[event.index] = event.delta.apply(self.parts[event.index])
                yield event

        def get(self):
            return native.ModelResponse(self.parts)

    model = _stream_model(monkeypatch, NativeStream())
    async with model.stream(ModelRequest((UserMessage("work"),))) as stream:
        chunks = [chunk async for chunk in stream]
    deltas = [c.tool_call_delta for c in chunks if c.tool_call_delta]
    assert [json.loads(d.arguments) for d in deltas] == [
        {"a": 1},
        {"a": 1, "b": 2},
        {"a": 3},
        {"a": 3, "b": 4},
    ]
    assert all(d.mode == ToolArgumentsMode.REPLACE for d in deltas)
    starts = [c.tool_call_start for c in chunks if c.tool_call_start]
    assert [start.call_id for start in starts] == ["early", "replacement"]
    final = stream.response().message.tool_calls[0]
    assert final.arguments == {"a": 3, "b": 4} and final.id == "replacement"


def _web_search_response(text: str = "It is sunny.") -> native.ModelResponse:
    return native.ModelResponse(
        [
            native.NativeToolCallPart("web_search", {"query": "weather"}, "srv"),
            native.NativeToolReturnPart("web_search", [{"title": "Forecast"}], "srv"),
            native.TextPart(text),
        ],
        finish_reason="tool_call",
    )


async def test_provider_native_tool_deltas_are_not_previewed_or_executed(monkeypatch):

    search = native.NativeToolCallPart("web_search", None, "srv", provider_name="anthropic")
    native_events = [
        native.PartStartEvent(index=0, part=native.ToolCallPart("add", None, "call")),
        native.PartStartEvent(index=0, part=search),
        native.PartDeltaEvent(index=0, delta=native.ToolCallPartDelta(args_delta='{"q":"x"}')),
    ]

    class NativeStream:
        async def __aiter__(self):
            for event in native_events:
                yield event

        def get(self):
            return _web_search_response()

    model = _stream_model(monkeypatch, NativeStream())
    async with model.stream(ModelRequest((UserMessage("work"),))) as stream:
        chunks = [chunk async for chunk in stream]
    assert [c.tool_call_start.name for c in chunks if c.tool_call_start] == ["add"]
    assert not [c for c in chunks if c.tool_call_delta or c.tool_call]
    response = stream.response()
    assert response.message.text == "It is sunny." and response.message.tool_calls == ()
    assert response.stop_reason == StopReason.END


async def test_native_tools_are_forwarded_and_their_parts_replay_from_provider_state():
    from pydantic_ai import WebSearchTool

    received = []

    def respond(messages, info):
        received.append((messages, info.model_request_parameters.native_tools))
        return _web_search_response()

    search = WebSearchTool(max_uses=2)
    model = PydanticAIModel(FunctionModel(respond), native_tools=[search])
    first = await model.request(ModelRequest((UserMessage("weather?"),)))
    assert first.message.text == "It is sunny." and first.message.tool_calls == ()
    assert first.stop_reason == StopReason.END
    await model.request(ModelRequest((UserMessage("weather?"), first.message, UserMessage("more"))))
    assert [tools for _, tools in received] == [[search], [search]]
    replayed = received[-1][0][1].parts
    assert [type(part) for part in replayed] == [
        native.NativeToolCallPart,
        native.NativeToolReturnPart,
        native.TextPart,
    ]


@pytest.mark.parametrize(
    "native_tools",
    [
        pytest.param(["web_search"], id="tool-names"),
        "web_search",
        pytest.param([object()], id="unrelated-objects"),
    ],
)
def test_native_tools_must_be_pydantic_ai_native_tool_instances(native_tools):
    from pydantic_ai import WebSearchTool

    with pytest.raises(ConfigError, match="native_tools"):
        PydanticAIModel(FunctionModel(lambda m, i: None), native_tools=native_tools)
    with pytest.raises(ConfigError, match="native_tools"):
        PydanticAIModel(FunctionModel(lambda m, i: None), native_tools=WebSearchTool())


@pytest.mark.parametrize("arguments", ['{"a":', "[1,2]", "null", '{"a":NaN}'])
async def test_invalid_native_argument_preview_remains_a_malformed_completed_call(arguments):
    async def chunks(messages, info):
        yield {0: DeltaToolCall("add", arguments, tool_call_id="invalid")}

    model = PydanticAIModel(FunctionModel(stream_function=chunks))
    async with model.stream(ModelRequest((UserMessage("add"),))) as stream:
        chunks = [chunk async for chunk in stream]
        response = stream.response()
    assert any(c.tool_call_delta.arguments == arguments for c in chunks if c.tool_call_delta)
    call = response.message.tool_calls[0]
    assert call.malformed is not None and call.arguments == {}
    assert call.malformed.text == arguments


async def test_native_object_arguments_that_are_not_json_remain_malformed():
    model = PydanticAIModel(
        FunctionModel(
            lambda messages, info: native.ModelResponse(
                [native.ToolCallPart("add", {"a": {1, 2}}, "set")]
            )
        )
    )
    response = await model.request(ModelRequest((UserMessage("add"),)))
    call = response.message.tool_calls[0]
    assert call.malformed is not None and call.arguments == {}
    assert call.malformed.text == repr({"a": {1, 2}})


async def test_non_streaming_request_and_settings_are_delegated_to_pydantic_ai():
    seen = []

    def respond(messages, info):
        seen.append(info.model_settings)
        return native.ModelResponse([native.TextPart("answer")])

    model = PydanticAIModel(FunctionModel(respond), settings=GenerationSettings(temperature=0.5))
    response = await model.request(
        ModelRequest((UserMessage("hi"),), settings=GenerationSettings(temperature=0))
    )
    assert response.message.text == "answer" and seen == [{"temperature": 0}]


def test_native_models_require_an_explicit_adapter_at_the_agent_boundary():
    model = FunctionModel(lambda messages, info: native.ModelResponse([native.TextPart("ok")]))
    with pytest.raises(ConfigError, match="wrap native"):
        Agent(model=model)


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"format": "another-adapter.response"}, id="format"),
        pytest.param({"version": 3}, id="version"),
        pytest.param({"provider": "another-provider"}, id="provider"),
        pytest.param({"model": "another-model"}, id="model"),
    ],
)
async def test_another_model_continues_from_the_neutral_message(changes):
    received = []

    def respond(messages, info):
        received.append(messages)
        return native.ModelResponse([native.TextPart("original")])

    model = PydanticAIModel(FunctionModel(respond))
    message = (await model.request(ModelRequest((UserMessage("hi"),)))).message
    state = message.provider_state
    assert state.format == "pydantic-ai.response" and state.version == 1
    assert state.provider == model.info.provider and state.model == model.info.name
    foreign = replace(message, provider_state=replace(state, **changes))
    await model.request(ModelRequest((foreign, UserMessage("continue"))))
    await model.request(
        ModelRequest((replace(foreign, provider_state=None), UserMessage("continue")))
    )
    replayed, cleared = (next(item.parts for item in history) for history in received[1:])
    assert [part.content for part in replayed] == ["original"]
    assert [part.content for part in cleared] == ["original"]


@pytest.mark.parametrize("source", ["native", "adapter", "run"])
async def test_effective_output_limit_is_budgeted_before_the_provider_is_called(source):
    seen = []

    async def stream(messages, info):
        seen.append(info.model_settings)
        yield "answer"

    provider = FunctionModel(
        stream_function=stream, settings={"max_tokens": 900} if source == "native" else None
    )
    model = PydanticAIModel(
        provider, settings=GenerationSettings(max_tokens=900) if source == "adapter" else None
    )
    context = Context(max_tokens=500)
    async with Agent(model=model, context=context).session() as session:
        with pytest.raises(ContextBudgetExceeded) as error:
            await session.run(
                "hi", settings=GenerationSettings(max_tokens=900) if source == "run" else None
            )
        assert error.value.reserve_tokens == 900
        assert seen == []


async def test_recorded_request_and_provider_share_resolved_settings():
    seen = []

    async def stream(messages, info):
        seen.append(info.model_settings)
        yield "answer"

    model = PydanticAIModel(
        FunctionModel(stream_function=stream, settings={"max_tokens": 700}),
        settings=GenerationSettings(max_tokens=900, temperature=0.5),
    )
    async with Agent(model=model).session() as session:
        session_audit = Audit(session)
        await session.run("hi", settings=GenerationSettings(max_tokens=200))
        request = session_audit.requests[-1]
        assert request.settings == GenerationSettings(max_tokens=200, temperature=0.5)
        assert seen == [{"max_tokens": 200, "temperature": 0.5}]


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"content": "replacement content"}, id="content"),
        pytest.param({"reasoning": "redacted"}, id="reasoning"),
        pytest.param({"tool_calls": (ToolCall("changed", {}, "call"),)}, id="tool-calls"),
    ],
)
async def test_edited_signed_history_requires_explicit_provider_state_invalidation(changes):
    received = []

    def respond(messages, info):
        received.append(messages)
        return native.ModelResponse(
            [native.ThinkingPart("plan", signature="signature"), native.TextPart("original")]
        )

    model = PydanticAIModel(FunctionModel(respond))
    original = (await model.request(ModelRequest((UserMessage("hi"),)))).message
    edited = replace(original, **changes)
    with pytest.raises(InvalidRequest, match="clear provider_state"):
        await model.request(ModelRequest((edited,)))
    assert len(received) == 1
    await model.request(ModelRequest((replace(edited, provider_state=None),)))
    parts = received[-1][0].parts
    assert not any(isinstance(part, native.ThinkingPart) for part in parts)
    assert (
        "".join(part.content for part in parts if isinstance(part, native.TextPart)) == edited.text
    )


def test_missing_optional_integration_names_the_correct_provider_extra(monkeypatch):
    import builtins

    original = builtins.__import__

    def missing(name, *args, **kwargs):
        if name.startswith("pydantic_ai"):
            raise ImportError("not installed")
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", missing)
    with pytest.raises(ConfigError, match=r"harnessed\[anthropic\]"):
        PydanticAIModel("anthropic:fixture")


async def test_session_settings_are_durable_and_reach_each_step_of_the_turn():
    seen = []

    async def stream(messages, info):
        seen.append(info.model_settings)
        if len(seen) == 1:
            yield {0: DeltaToolCall("add", '{"a":1,"b":2}', tool_call_id="call")}
        else:
            yield "3"

    async with Agent(
        model=PydanticAIModel(FunctionModel(stream_function=stream)), plugins=[Calculator()]
    ).session() as session:
        session_audit = Audit(session)
        await session.run("Add", settings=GenerationSettings(temperature=0.1))
        replay = AuditProjection([roundtrip(event) for event in session_audit.events])
        assert [request.settings.temperature for request in replay.requests] == [0.1, 0.1]
    assert seen == [{"temperature": 0.1}, {"temperature": 0.1}]


async def test_native_authentication_errors_map_to_host_error_types():
    from pydantic_ai import exceptions

    def denied(messages, info):
        raise exceptions.ModelHTTPError(401, "fixture", body={"error": "invalid key"})

    model = PydanticAIModel(FunctionModel(denied))
    with pytest.raises(AuthError):
        await model.request(ModelRequest((UserMessage("hi"),)))


@pytest.mark.parametrize(
    "status,expected",
    [
        (429, RateLimited),
        (422, InvalidRequest),
        (503, ProviderUnavailable),
    ],
)
async def test_native_http_failures_map_without_a_second_retry_layer(status, expected):
    from pydantic_ai import exceptions

    calls = []

    def failed(messages, info):
        calls.append(True)
        raise exceptions.ModelHTTPError(status, "fixture", body={"error": "unavailable"})

    with pytest.raises(expected) as error:
        await PydanticAIModel(FunctionModel(failed)).request(ModelRequest((UserMessage("hi"),)))
    assert error.value.status_code == status and len(calls) == 1


async def test_user_images_are_translated_without_flattening_the_prompt():
    received = []

    def respond(messages, info):
        received.extend(messages)
        return native.ModelResponse(parts=[native.TextPart("seen")])

    request = ModelRequest(
        (UserMessage((TextPart("Look"), ImagePart("https://example.test/image.png"))),)
    )
    await PydanticAIModel(FunctionModel(respond)).request(request)
    prompt = received[-1].parts[0].content
    assert prompt[0] == "Look" and isinstance(prompt[1], native.ImageUrl)
    assert prompt[1].url == "https://example.test/image.png"


@pytest.mark.parametrize("model_input", ["string", "native", "adapter"])
async def test_sessions_enter_native_model_contexts_and_support_reuse(monkeypatch, model_input):
    import pydantic_ai.models as models

    depth = [0]

    class ResourceModel(FunctionModel):
        async def __aenter__(self):
            depth[0] += 1
            return self

        async def __aexit__(self, *exc):
            depth[0] -= 1

    async def chunks(messages, info):
        assert depth[0] > 0
        yield "done"

    model = ResourceModel(stream_function=chunks)
    original = models.infer_model
    monkeypatch.setattr(
        models,
        "infer_model",
        lambda value, *a, **kw: model if isinstance(value, str) else original(value, *a, **kw),
    )
    configured = "test:resource" if model_input == "string" else PydanticAIModel(model)
    app = Agent(model=configured)
    async with app.session() as one:
        assert depth[0] == 1
        async with app.session() as two:
            await asyncio.gather(one.run("One"), two.run("Two"))
            assert depth[0] == 2
        assert depth[0] == 1
    assert depth[0] == 0
    assert (await app.run("Reused")).text == "done"
    assert depth[0] == 0
    async with model:
        await app.run("Shared")
        assert depth[0] == 1
    assert depth[0] == 0


async def test_native_provider_closes_and_reopens_its_own_client_between_sessions():
    pytest.importorskip("openai")
    from pydantic_ai.models.openai import OpenAIResponsesModel
    from pydantic_ai.providers.openai import OpenAIProvider

    provider = OpenAIProvider(api_key="test")
    model = OpenAIResponsesModel("gpt-6.1-terra", provider=provider)
    agent = Agent(model=PydanticAIModel(model))
    async with agent.session():
        assert not provider.client.is_closed()
        async with Agent(model=PydanticAIModel(model)).session():
            assert not provider.client.is_closed()
        assert not provider.client.is_closed()
    assert provider.client.is_closed()

    async with model:
        assert not provider.client.is_closed()
        async with agent.session():
            assert not provider.client.is_closed()
        assert not provider.client.is_closed()
    assert provider.client.is_closed()


async def request_succeeds(adapter: PydanticAIModel, request: ModelRequest) -> None:
    assert (await adapter.request(request)).message.text == "done"


async def request_fails(adapter: PydanticAIModel, request: ModelRequest) -> None:
    with pytest.raises(RuntimeError, match="request failed"):
        await adapter.request(request)


@pytest.mark.parametrize(
    ("fails", "send", "exit_error"),
    [(False, request_succeeds, None), (True, request_fails, RuntimeError)],
    ids=["success", "failure"],
)
async def test_standalone_native_requests_exit_the_model_context_on_success_and_failure(
    fails, send, exit_error
):
    depth = [0]
    errors = []

    class ResourceModel(FunctionModel):
        async def __aenter__(self):
            depth[0] += 1
            return self

        async def __aexit__(self, exc_type, exc_val, exc_tb):
            depth[0] -= 1
            errors.append(exc_type)

    def respond(messages, info):
        assert depth[0] == 1
        if fails:
            raise RuntimeError("request failed")
        return native.ModelResponse(parts=[native.TextPart("done")])

    adapter = PydanticAIModel(ResourceModel(respond))
    request = ModelRequest((UserMessage("hi"),))
    await send(adapter, request)
    assert depth[0] == 0
    assert errors == [exit_error]


async def test_aborting_a_native_stream_closes_its_generator():
    closed, started = asyncio.Event(), asyncio.Event()
    depth = [0]
    errors = []

    class ResourceModel(FunctionModel):
        async def __aenter__(self):
            depth[0] += 1
            return self

        async def __aexit__(self, exc_type, exc_val, exc_tb):
            depth[0] -= 1
            errors.append(exc_type)

    async def chunks(messages, info):
        try:
            assert depth[0] == 1
            yield "partial"
            started.set()
            await asyncio.Event().wait()
        finally:
            closed.set()

    model = PydanticAIModel(ResourceModel(stream_function=chunks))

    async def consume():
        async with model.stream(ModelRequest((UserMessage("hi"),))) as stream:
            async for _ in stream:
                pass

    task = asyncio.create_task(consume())
    await asyncio.wait_for(started.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=5)
    assert closed.is_set()
    assert depth[0] == 0
    assert errors == [asyncio.CancelledError]


async def test_native_one_hour_cache_writes_keep_their_own_counter():
    def answer(messages, info):
        usage = RequestUsage(
            input_tokens=100, output_tokens=5, cache_write_tokens=40, cache_write_1h_tokens=30
        )
        return native.ModelResponse([native.TextPart("ok")], usage=usage)

    response = await PydanticAIModel(FunctionModel(answer)).request(
        ModelRequest((UserMessage("hi"),))
    )
    assert (response.usage.cache_write_tokens, response.usage.cache_write_1h_tokens) == (40, 30)


async def lose_connection(session, handle) -> None:
    with pytest.raises(RuntimeError, match="connection lost"):
        await handle.result()


async def abort_turn(session, handle) -> None:
    await session.abort()
    result = await handle.result()
    assert result.outcome is TurnOutcome.ABORTED


async def finish_turn(session, handle) -> None:
    result = await handle.result()
    assert result.stop_reason is StopReason.END


@pytest.mark.parametrize(
    ("outcome", "end"),
    [("failure", lose_connection), ("abort", abort_turn), ("success", finish_turn)],
    ids=["failure", "abort", "success"],
)
async def test_native_stream_usage_is_recorded_once_even_when_interrupted(outcome, end):
    started = asyncio.Event()

    class RecordedModel(FunctionModel):
        @asynccontextmanager
        async def request_stream(self, *args, **kwargs):
            async with super().request_stream(*args, **kwargs) as response:
                self.last_stream = response
                yield response

    async def chunks(messages, info):
        yield "This response was started and then interrupted."
        started.set()
        if outcome == "failure":
            raise RuntimeError("connection lost")
        if outcome == "abort":
            await asyncio.Event().wait()

    provider = RecordedModel(stream_function=chunks)
    async with Agent(model=PydanticAIModel(provider)).session() as session:
        session_audit = Audit(session)
        handle = await session.submit("hello")
        async with asyncio.timeout(3):
            await started.wait()
            await end(session, handle)
        usage = provider.last_stream.usage
        assert usage.input_tokens > 0 and usage.output_tokens > 0
        assert session.usage.input_tokens == usage.input_tokens
        assert session.usage.output_tokens == usage.output_tokens
        assert (
            sum(isinstance(event, ModelUsageRecordedEvent) for event in session_audit.events) == 1
        )


def _openai_sse(parts, finish):
    records = [
        {
            "id": "response",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "deepseek-chat",
            "choices": [{"index": 0, "delta": part, "finish_reason": None}],
        }
        for part in parts
    ]
    records.append(
        {
            "id": "response",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "deepseek-chat",
            "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }
    )
    return "".join(f"data: {json.dumps(record)}\n\n" for record in records) + "data: [DONE]\n\n"


async def test_native_deepseek_provider_round_trip_with_mock_http_transport():
    pytest.importorskip("openai")
    import httpx2
    from pydantic_ai.models.openai import OpenAIChatModel
    from pydantic_ai.providers.deepseek import DeepSeekProvider

    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        body = (
            _openai_sse(
                [
                    {"role": "assistant", "reasoning_content": "plan"},
                    {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call",
                                "type": "function",
                                "function": {"name": "add", "arguments": '{"a":1,"b":2}'},
                            }
                        ]
                    },
                ],
                "tool_calls",
            )
            if len(requests) == 1
            else _openai_sse([{"content": "3"}], "stop")
        )
        return httpx2.Response(200, text=body, headers={"content-type": "text/event-stream"})

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as client:
        model = OpenAIChatModel(
            "deepseek-chat", provider=DeepSeekProvider(api_key="test", http_client=client)
        )
        result = await Agent(model=PydanticAIModel(model), plugins=[Calculator()]).run("Add")
        assert result.text == "3" and not client.is_closed
    assistant = next(
        message for message in requests[1]["messages"] if message["role"] == "assistant"
    )
    assert assistant["reasoning_content"] == "plan"
    assert requests[1]["messages"][-1]["tool_call_id"] == "call"


class RetryAttempts(NamedTuple):
    started: list[events.ModelAttemptStartedEvent]
    finished: list[events.ModelAttemptFinishedEvent]


RATE_LIMIT_ENDINGS = pytest.mark.parametrize(
    ("exhausted", "raises", "outcome"),
    [
        (False, nullcontext, ModelAttemptOutcome.SUCCEEDED),
        (True, lambda: pytest.raises(RateLimited), ModelAttemptOutcome.FAILED),
    ],
    ids=["recovered", "exhausted"],
)


async def stream_through_rate_limits(*, instrumented, exhausted, raises) -> RetryAttempts:
    import httpx2
    from openai import AsyncOpenAI
    from pydantic_ai.models.openai import OpenAIChatModel
    from pydantic_ai.providers.openai import OpenAIProvider

    from harnessed.models import ModelAttemptStarted, report_model_diagnostic

    requests = 0
    observed = 0

    async def on_request(request):
        nonlocal observed
        observed += 1
        await report_model_diagnostic(ModelAttemptStarted(attempt=observed, max_retries=2))

    def respond(request):
        nonlocal requests
        requests += 1
        if requests < 3 or exhausted:
            return httpx2.Response(
                429,
                json={"error": {"message": "rate limited", "type": "rate_limit_error"}},
                headers={"retry-after-ms": "1"},
            )
        return httpx2.Response(
            200,
            text=_openai_sse([{"content": "answer"}], "stop"),
            headers={"content-type": "text/event-stream"},
        )

    async with (
        httpx2.AsyncClient(
            transport=httpx2.MockTransport(respond),
            event_hooks={"request": [on_request]} if instrumented else {},
        ) as http,
        AsyncOpenAI(api_key="test", max_retries=2, http_client=http) as client,
    ):
        model = OpenAIChatModel("fixture", provider=OpenAIProvider(openai_client=client))
        notifications = []
        async with Agent(model=PydanticAIModel(model)).session() as session:

            async def consume():
                async with session.stream("work") as run_stream:
                    await record_events(run_stream, notifications)

            with raises():
                await consume()
            assert requests == 3
            assert not any(isinstance(e, events.ModelRetryScheduledEvent) for e in notifications)
    starts = [e for e in notifications if isinstance(e, events.ModelAttemptStartedEvent)]
    finished = [e for e in notifications if isinstance(e, events.ModelAttemptFinishedEvent)]
    return RetryAttempts(starts, finished)


@RATE_LIMIT_ENDINGS
async def test_real_sdk_retries_are_counted_when_public_http_hooks_report_them(
    exhausted, raises, outcome
):
    attempts = await stream_through_rate_limits(
        instrumented=True, exhausted=exhausted, raises=raises
    )
    assert [e.attempt for e in attempts.started] == [1, 2, 3]
    assert attempts.finished[-1].retry_count == 2 and attempts.finished[-1].max_retries == 2
    assert attempts.finished[-1].outcome is outcome


@RATE_LIMIT_ENDINGS
async def test_real_sdk_retries_are_not_counted_without_public_http_hooks(
    exhausted, raises, outcome
):
    attempts = await stream_through_rate_limits(
        instrumented=False, exhausted=exhausted, raises=raises
    )
    assert not attempts.started and len(attempts.finished) == 1
    assert attempts.finished[0].attempt is attempts.finished[0].retry_count is None
    assert attempts.finished[-1].outcome is outcome


def _anthropic_sse(*, tool_call):
    frames = [
        {
            "type": "message_start",
            "message": {
                "id": "message",
                "type": "message",
                "role": "assistant",
                "content": [],
                "model": "claude-sonnet-5-5",
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 10, "output_tokens": 1},
            },
        },
    ]
    if tool_call:
        frames += [
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "thinking", "thinking": ""},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "thinking_delta", "thinking": "plan"},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "signature_delta", "signature": "opaque-signature"},
            },
            {"type": "content_block_stop", "index": 0},
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "tool_use", "id": "call", "name": "add", "input": {}},
            },
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "input_json_delta", "partial_json": '{"a":1,"b":2}'},
            },
            {"type": "content_block_stop", "index": 1},
        ]
    else:
        frames += [
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "3"},
            },
            {"type": "content_block_stop", "index": 0},
        ]
    frames += [
        {
            "type": "message_delta",
            "delta": {
                "stop_reason": "tool_use" if tool_call else "end_turn",
                "stop_sequence": None,
            },
            "usage": {"output_tokens": 5},
        },
        {"type": "message_stop"},
    ]
    return "".join(f"event: {frame['type']}\ndata: {json.dumps(frame)}\n\n" for frame in frames)


async def test_native_anthropic_provider_preserves_signed_thinking_across_tool_rounds():
    pytest.importorskip("anthropic")
    import httpx2
    from pydantic_ai.models.anthropic import AnthropicModel
    from pydantic_ai.providers.anthropic import AnthropicProvider

    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx2.Response(
            200,
            text=_anthropic_sse(tool_call=len(requests) == 1),
            headers={"content-type": "text/event-stream"},
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as client:
        model = AnthropicModel(
            "claude-sonnet-5-5", provider=AnthropicProvider(api_key="test", http_client=client)
        )
        result = await Agent(
            model=PydanticAIModel(model), instructions="Fixed rules.", plugins=[Calculator()]
        ).run(
            "Add",
            settings=GenerationSettings(
                provider_options={
                    "anthropic_cache_instructions": True,
                    "anthropic_cache_tool_definitions": True,
                }
            ),
        )
        assert result.text == "3" and not client.is_closed
    assistant = next(
        message for message in requests[1]["messages"] if message["role"] == "assistant"
    )
    thinking = next(part for part in assistant["content"] if part["type"] == "thinking")
    assert thinking["thinking"] == "plan" and thinking["signature"] == "opaque-signature"
    assert requests[0]["system"][-1]["cache_control"]["type"] == "ephemeral"
    assert requests[0]["tools"][-1]["cache_control"]["type"] == "ephemeral"


async def test_unsigned_partial_reasoning_is_not_sent_back_to_a_native_provider():
    received = []

    def respond(messages, info):
        received.extend(messages)
        return native.ModelResponse([native.TextPart("continued")])

    model = PydanticAIModel(FunctionModel(respond))
    partial = AssistantMessage("visible partial", reasoning="interrupted unsigned thought")
    response = await model.request(ModelRequest((partial, UserMessage("continue"))))
    assert response.message.text == "continued" and partial.reasoning
    parts = [
        part
        for message in received
        if isinstance(message, native.ModelResponse)
        for part in message.parts
    ]
    assert not any(isinstance(part, native.ThinkingPart) for part in parts)
    assert any(isinstance(part, native.TextPart) and part.content == partial.text for part in parts)


async def test_multimodal_tool_returns_are_native_parts_with_preserved_image_detail():
    received = []

    def respond(messages, info):
        received.extend(messages)
        return native.ModelResponse([native.TextPart("seen")])

    model = PydanticAIModel(FunctionModel(respond))
    response = await model.request(
        ModelRequest(
            (
                AssistantMessage(tool_calls=(ToolCall("snapshot", id="call"),)),
                ToolMessage(
                    (
                        TextPart("page"),
                        ImagePart("https://example.test/page.png", ImageDetail.ORIGINAL),
                    ),
                    tool_call_id="call",
                ),
            )
        )
    )
    assert response.message.text == "seen"
    returned = next(
        part
        for message in received
        if isinstance(message, native.ModelRequest)
        for part in message.parts
        if isinstance(part, native.ToolReturnPart)
    )
    assert returned.content[0] == "page"
    assert isinstance(returned.content[1], native.ImageUrl)
    assert returned.content[1].vendor_metadata == {"detail": "high"}


@pytest.mark.parametrize(
    "status, exit_code, outcome",
    [
        ("ok", 0, "success"),
        ("error", None, "failed"),
        ("ok", 3, "failed"),
        ("denied", None, "denied"),
        ("unavailable", None, "failed"),
    ],
)
async def test_tool_status_is_not_lost_in_native_model_history(status, exit_code, outcome):
    received = []

    def respond(messages, info):
        received.extend(messages)
        return native.ModelResponse([native.TextPart("done")])

    model = PydanticAIModel(FunctionModel(respond))
    await model.request(
        ModelRequest(
            (
                AssistantMessage(tool_calls=(ToolCall("work", id="call"),)),
                ToolMessage(
                    "result", tool_call_id="call", status=ToolStatus(status), exit_code=exit_code
                ),
            )
        )
    )
    returned = next(
        part
        for message in received
        if isinstance(message, native.ModelRequest)
        for part in message.parts
        if isinstance(part, native.ToolReturnPart)
    )
    assert returned.outcome == outcome


class Weather(Plugin):
    @tool(deferred=False, readonly=True)
    def local_time(self, city: str) -> str:
        return "noon"

    @tool(deferred=True, readonly=True)
    def tide_table(self, harbour: str) -> str:
        return "high"

    @tool(readonly=True, description="Forecast the weather for a city.")
    def weather_forecast(self, city: str) -> str:
        return "sunny"


def _anthropic_reply(name=None, arguments=None):
    frames = [
        {
            "type": "message_start",
            "message": {
                "id": "message",
                "type": "message",
                "role": "assistant",
                "content": [],
                "model": "claude-sonnet-5-5",
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 10, "output_tokens": 1},
            },
        },
    ]
    if name is None:
        start = {"type": "text", "text": ""}
        delta = {"type": "text_delta", "text": "done"}
    else:
        start = {"type": "tool_use", "id": f"call_{name}", "name": name, "input": {}}
        delta = {"type": "input_json_delta", "partial_json": json.dumps(arguments)}
    frames += [
        {"type": "content_block_start", "index": 0, "content_block": start},
        {"type": "content_block_delta", "index": 0, "delta": delta},
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {
                "stop_reason": "end_turn" if name is None else "tool_use",
                "stop_sequence": None,
            },
            "usage": {"output_tokens": 5},
        },
        {"type": "message_stop"},
    ]
    return "".join(f"event: {frame['type']}\ndata: {json.dumps(frame)}\n\n" for frame in frames)


async def test_anthropic_reveals_deferred_tools_through_tool_references_with_stable_tools():
    pytest.importorskip("anthropic")
    import httpx2
    from pydantic_ai.models.anthropic import AnthropicModel
    from pydantic_ai.providers.anthropic import AnthropicProvider

    replies = [
        _anthropic_reply("search_tools", {"queries": ["weather"]}),
        _anthropic_reply("weather_forecast", {"city": "Kiel"}),
        _anthropic_reply(),
    ]
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx2.Response(
            200, text=replies[len(requests) - 1], headers={"content-type": "text/event-stream"}
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as client:
        model = AnthropicModel(
            "claude-sonnet-5-5", provider=AnthropicProvider(api_key="test", http_client=client)
        )
        agent = Agent(model=PydanticAIModel(model), plugins=[Weather(), ToolSearch()])
        result = await agent.run("Weather in Kiel?")

    assert result.text == "done"
    first, after_search, after_call = (request["tools"] for request in requests)
    assert first == after_search == after_call
    deferred = {tool["name"] for tool in first if tool.get("defer_loading")}
    assert deferred == {"tide_table", "weather_forecast"}
    search = next(tool for tool in first if tool["name"] == "search_tools")
    assert "weather_forecast" in search["description"]
    assert "Forecast the weather for a city." in search["description"]
    assert "local_time" not in search["description"]
    assert {tool["name"] for tool in first} == deferred | {
        "local_time",
        "search_tools",
    } | SKILL_TOOLS
    reveal = next(
        part
        for message in requests[2]["messages"]
        if isinstance(message["content"], list)
        for part in message["content"]
        if part.get("tool_use_id") == "call_search_tools"
    )
    assert reveal["content"] == [{"type": "tool_reference", "tool_name": "weather_forecast"}]


def _revealed_request() -> ModelRequest:
    schema = {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}
    queries = {
        "type": "object",
        "properties": {"queries": {"type": "array", "items": {"type": "string"}}},
        "required": ["queries"],
    }
    search = ToolCall("search_tools", {"queries": ["weather"]}, "search")
    found = ToolMessage("Found", tool_call_id="search", revealed_tools=("weather_forecast",))
    return ModelRequest(
        (UserMessage("Weather in Kiel?"), AssistantMessage(tool_calls=(search,)), found),
        (
            ToolDefinition("local_time", "Tell the time", schema),
            ToolDefinition("search_tools", "Find tools", queries, kind=ToolKind.TOOL_SEARCH),
            ToolDefinition("tide_table", "Tides", schema, deferred=True),
            ToolDefinition("weather_forecast", "Weather", schema, deferred=True),
        ),
    )


def _openai_response(text: str) -> dict[str, object]:
    return {
        "id": "response",
        "object": "response",
        "created_at": 0,
        "model": "gpt-6.1-terra",
        "status": "completed",
        "output": [
            {
                "type": "message",
                "id": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": text, "annotations": []}],
            }
        ],
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
        "usage": {
            "input_tokens": 1,
            "output_tokens": 1,
            "total_tokens": 2,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens_details": {"reasoning_tokens": 0},
        },
    }


@pytest.mark.parametrize(
    ("status", "expected_tools"),
    [(ToolStatus.OK, ["weather_forecast"]), (ToolStatus.ERROR, []), (ToolStatus.DENIED, [])],
)
async def test_openai_responses_replays_tool_search_with_stable_tools(status, expected_tools):
    pytest.importorskip("openai")
    import httpx2
    from pydantic_ai.models.openai import OpenAIResponsesModel
    from pydantic_ai.providers.openai import OpenAIProvider

    bodies = []

    def respond(request):
        bodies.append(json.loads(request.content))
        return httpx2.Response(200, json=_openai_response("done"))

    revealed = _revealed_request()
    before = replace(revealed, messages=revealed.messages[:1])
    returned = ToolMessage(
        "Search result", tool_call_id="search", status=status, revealed_tools=("weather_forecast",)
    )
    after = replace(revealed, messages=(*revealed.messages[:2], returned))
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as client:
        native_model = OpenAIResponsesModel(
            "gpt-6.1-terra", provider=OpenAIProvider(api_key="test", http_client=client)
        )
        model = PydanticAIModel(native_model)
        await model.request(before)
        await model.request(after)

    assert bodies[0]["tools"] == bodies[1]["tools"]
    search, *functions = bodies[0]["tools"]
    assert (search["type"], search["execution"]) == ("tool_search", "client")
    assert {tool["name"] for tool in functions if tool.get("defer_loading")} == {
        "tide_table",
        "weather_forecast",
    }
    call, output = bodies[1]["input"][1:]
    assert (call["type"], call["arguments"]) == ("tool_search_call", {"queries": ["weather"]})
    assert output["type"] == "tool_search_output"
    assert output["call_id"] == call["call_id"]
    assert [tool["name"] for tool in output["tools"]] == expected_tools


@pytest.mark.parametrize(
    ("model_name", "search_type", "listed"),
    [("gpt-6.1-terra", "tool_search", False), ("gpt-4.1", "function", True)],
)
async def test_responses_lists_tools_only_when_native_discovery_is_missing(
    model_name, search_type, listed
):
    pytest.importorskip("openai")
    import httpx2
    from pydantic_ai.models.openai import OpenAIResponsesModel
    from pydantic_ai.providers.openai import OpenAIProvider

    bodies = []

    def respond(request):
        bodies.append(json.loads(request.content))
        return httpx2.Response(
            200,
            text=_responses_sse(_openai_response("done")),
            headers={"content-type": "text/event-stream"},
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as client:
        provider = OpenAIProvider(api_key="test", http_client=client)
        model = PydanticAIModel(OpenAIResponsesModel(model_name, provider=provider))
        await Agent(model=model, plugins=[Weather(), ToolSearch()]).run("Weather?")

    tools = bodies[0]["tools"]
    search = next(t for t in tools if t["type"] == "tool_search" or t.get("name") == "search_tools")
    assert search["type"] == search_type
    assert ("weather_forecast" in search["description"]) is listed
    assert json.dumps(tools).count("Forecast the weather for a city.") == 1


async def test_providers_without_native_tool_search_receive_revealed_tools_in_full():
    pytest.importorskip("openai")
    import httpx2
    from pydantic_ai.models.openai import OpenAIChatModel
    from pydantic_ai.providers.deepseek import DeepSeekProvider

    bodies = []
    search = {
        "index": 0,
        "id": "call_search_tools",
        "type": "function",
        "function": {"name": "search_tools", "arguments": '{"queries":["weather"]}'},
    }
    replies = [
        _openai_sse([{"role": "assistant", "tool_calls": [search]}], "tool_calls"),
        _openai_sse([{"content": "done"}], "stop"),
    ]

    def respond(request):
        bodies.append(json.loads(request.content))
        body = replies[len(bodies) - 1]
        return httpx2.Response(200, text=body, headers={"content-type": "text/event-stream"})

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as client:
        native_model = OpenAIChatModel(
            "deepseek-chat", provider=DeepSeekProvider(api_key="test", http_client=client)
        )
        model = PydanticAIModel(native_model)
        await Agent(model=model, plugins=[Weather(), ToolSearch()]).run("Weather?")

    before, after = (
        {t["function"]["name"]: t["function"] for t in body["tools"]} for body in bodies
    )
    assert before.keys() == {"local_time", "search_tools"} | SKILL_TOOLS
    assert after.keys() == before.keys() | {"weather_forecast"}
    assert before["search_tools"] == after["search_tools"]
    assert "weather_forecast" in before["search_tools"]["description"]
    assert "tide_table" in before["search_tools"]["description"]
    assert after["weather_forecast"]["parameters"]["required"] == ["city"]


def _responses_frames(response):
    frames = [{"type": "response.created", "response": {**response, "output": []}}]
    for index, item in enumerate(response["output"]):
        if item["type"] == "function_call":
            frames.extend(
                [
                    {
                        "type": "response.output_item.added",
                        "output_index": index,
                        "item": {**item, "arguments": ""},
                    },
                    {
                        "type": "response.function_call_arguments.delta",
                        "output_index": index,
                        "item_id": item["id"],
                        "delta": item["arguments"],
                    },
                    {"type": "response.output_item.done", "output_index": index, "item": item},
                ]
            )
            continue
        if item["type"] == "compaction":
            frames.append(
                {
                    "type": "response.output_item.added",
                    "output_index": index,
                    "item": {**item, "encrypted_content": ""},
                }
            )
            frames.append(
                {"type": "response.output_item.done", "output_index": index, "item": item}
            )
            continue
        frames.append(
            {
                "type": "response.output_item.added",
                "output_index": index,
                "item": {**item, "content": []},
            }
        )
        text = item["content"][0]["text"]
        frames.extend(
            {
                "type": "response.output_text.delta",
                "output_index": index,
                "content_index": 0,
                "item_id": item["id"],
                "delta": fragment,
            }
            for fragment in (text[:2], text[2:])
        )
        frames.append({"type": "response.output_item.done", "output_index": index, "item": item})
    frames.append({"type": "response.completed", "response": response})
    return [json.dumps({**frame, "sequence_number": i}) for i, frame in enumerate(frames)]


def _responses_sse(response):
    return "".join(f"data: {frame}\n\n" for frame in _responses_frames(response))


async def test_chat_completions_rejects_required_compaction_even_for_a_gpt_model():
    pytest.importorskip("openai")
    from pydantic_ai.models.openai import OpenAIChatModel
    from pydantic_ai.providers.openai import OpenAIProvider

    model = PydanticAIModel(OpenAIChatModel("gpt-5", provider=OpenAIProvider(api_key="test")))
    context = Context(compaction=ServerSideCompaction(threshold_tokens=8000))
    with pytest.raises(ConfigError, match=r"ServerSideCompaction.*gpt-5.*OpenAI Responses"):
        async with Agent(model=model, context=context).session():
            pytest.fail("The Chat Completions adapter cannot request Responses compaction")


async def test_responses_compaction_honors_a_profile_that_disables_context_management():
    pytest.importorskip("openai")
    from pydantic_ai.models.openai import OpenAIResponsesModel
    from pydantic_ai.profiles.openai import OpenAIModelProfile
    from pydantic_ai.providers.openai import OpenAIProvider

    profile = OpenAIModelProfile(openai_unsupported_model_settings=["openai_context_management"])
    model = PydanticAIModel(
        OpenAIResponsesModel("gpt-5", provider=OpenAIProvider(api_key="test"), profile=profile)
    )
    context = Context(compaction=ServerSideCompaction(threshold_tokens=8000))
    with pytest.raises(ConfigError, match=r"ServerSideCompaction.*gpt-5"):
        async with Agent(model=model, context=context).session():
            pytest.fail("An unsupported profile would silently discard the setting")


async def test_responses_compaction_preserves_prompt_prefix_and_reopens_encrypted_window():
    pytest.importorskip("openai")
    import httpx2
    from pydantic_ai.models.openai import OpenAIResponsesModel
    from pydantic_ai.providers.openai import OpenAIProvider

    bodies = []
    item = {"type": "compaction", "id": "cmp_1", "encrypted_content": "opaque"}

    def respond(request):
        bodies.append(request.content)
        response = _openai_response(f"reply {len(bodies)}")
        if len(bodies) == 3:
            response["output"].insert(0, item)
        return httpx2.Response(
            200, text=_responses_sse(response), headers={"content-type": "text/event-stream"}
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as client:
        provider = OpenAIProvider(api_key="test", http_client=client)
        model = PydanticAIModel(OpenAIResponsesModel("gpt-6.1-terra", provider=provider))
        agent = Agent(
            model=model,
            instructions="Use the calculator.",
            context=Context(compaction=ServerSideCompaction(threshold_tokens=8000)),
            plugins=[Calculator()],
        )
        async with agent.session() as session:
            await session.run("first")
            await session.run("second")
            result = await session.run("third")
            assert result.text == "reply 3"
            assert await session.compact() is None
            state = SessionState.from_json(session.state().to_json())
        async with agent.session(state=state) as session:
            audit = Audit(session)
            await session.run("fourth")
            assert "first" in [message.text for message in session.messages]
            assert [message.text for message in audit.requests[-1].messages] == [
                "Use the calculator.",
                "reply 3",
                "fourth",
            ]

    instructions = {
        "type": "input_text",
        "text": "Use the calculator.",
        "prompt_cache_breakpoint": {"mode": "explicit"},
    }
    add = (
        b'{"name":"add","parameters":{"additionalProperties":false,'
        b'"properties":{"a":{"type":"integer"},"b":{"type":"integer"}},'
        b'"required":["a","b"],"type":"object"},"type":"function","description":"",'
        b'"strict":true}'
    )
    catalogs = {body[body.index(b'"tools":[') :].partition(b"}]")[0] for body in bodies}
    assert len(catalogs) == 1
    assert len(bodies) == 4
    for body in bodies:
        assert add in body
        assert json.loads(body)["context_management"] == [
            {"type": "compaction", "compact_threshold": 8000}
        ]
    for previous, current in pairwise(bodies[:3]):
        assert json.loads(previous)["input"][0] == {"role": "system", "content": [instructions]}
        encoded = previous.split(b'"input":', 1)[1].decode()
        _, end = json.JSONDecoder().raw_decode(encoded)
        assert b'"input":' + encoded[: end - 1].encode() + b"," in current
    system, replayed, answer, followup = json.loads(bodies[-1])["input"]
    assert system["role"] == "system" and replayed == item
    assert answer["content"][0]["text"] == "reply 3"
    assert followup == {"role": "user", "content": "fourth"}
    assert "openai_context_management" not in model.settings.provider_options


async def test_responses_compaction_round_trips_in_direct_requests():
    pytest.importorskip("openai")
    import httpx2
    from pydantic_ai import CodeExecutionTool
    from pydantic_ai.models.openai import OpenAIResponsesModel
    from pydantic_ai.providers.openai import OpenAIProvider

    bodies = []
    item = {"type": "compaction", "id": "cmp_2", "encrypted_content": "carry"}

    def respond(request):
        bodies.append(json.loads(request.content))
        response = _openai_response("ok")
        response["output"].append(item)
        return httpx2.Response(200, json=response)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as client:
        provider = OpenAIProvider(api_key="test", http_client=client)
        model = PydanticAIModel(
            OpenAIResponsesModel("gpt-6.1-terra", provider=provider),
            native_tools=[CodeExecutionTool()],
        )
        request = ModelRequest(
            (SystemMessage("task"), SystemMessage("summary"), UserMessage("before"))
        )
        prepared = model.prepare_server_compaction(request, threshold_tokens=9000)
        with pytest.raises(ConfigError, match="openai_context_management"):
            model.prepare_server_compaction(prepared, threshold_tokens=8000)
        response = await model.request(prepared)
        assert response.message.answer_text == "ok"
        await model.request(
            request.append_message(response.message).append_message(UserMessage("go"))
        )

    assert bodies[0]["context_management"] == [{"type": "compaction", "compact_threshold": 9000}]
    assert bodies[0]["tools"] == [{"type": "code_interpreter", "container": {"type": "auto"}}]
    assert "context_management" not in bodies[1]
    assert bodies[1]["input"] == [
        {"role": "system", "content": "task"},
        {"role": "system", "content": "summary"},
        item,
        {"role": "user", "content": "go"},
    ]


async def test_native_compaction_sends_the_history_to_openai_and_replays_its_item():
    pytest.importorskip("openai")
    import httpx2
    from pydantic_ai import (
        ModelMessagesTypeAdapter,
        ModelResponse as NativeResponse,
        TextPart as NativeTextPart,
    )
    from pydantic_ai.models.function import FunctionModel
    from pydantic_ai.models.openai import OpenAIResponsesModel
    from pydantic_ai.providers.openai import OpenAIProvider

    requests = []
    item = {"type": "compaction", "id": "cmp_1", "encrypted_content": "opaque"}

    def respond(request):
        body = json.loads(request.content)
        requests.append((request.url.path, body))
        if request.url.path.endswith("/compact"):
            return httpx2.Response(
                200,
                json={
                    "id": "resp_compact",
                    "object": "response.compaction",
                    "created_at": 1,
                    "output": [item],
                    "usage": {
                        "input_tokens": 139,
                        "input_tokens_details": {"cached_tokens": 100, "cache_write_tokens": 0},
                        "output_tokens": 38,
                        "output_tokens_details": {"reasoning_tokens": 8},
                        "total_tokens": 177,
                    },
                },
            )
        return httpx2.Response(
            200,
            text=_responses_sse(_openai_response("reply " * 300)),
            headers={"content-type": "text/event-stream"},
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as client:
        provider = OpenAIProvider(api_key="test", http_client=client)
        model = PydanticAIModel(OpenAIResponsesModel("gpt-6.1-terra", provider=provider))
        assert model.supports_native_compaction
        compaction = Compaction(trigger=lambda _: False, keep_last_steps=1, native=True)
        agent = Agent(
            model=model,
            instructions="Use the calculator.",
            context=Context(compaction=compaction),
            plugins=[Calculator()],
        )
        async with agent.session() as session:
            await session.run("first")
            await session.run("second")
            applied = await session.compact()
            assert applied is not None and applied.freed_tokens > 0
            state = SessionState.from_json(session.state().to_json())
        async with agent.session(state=state) as session:
            await session.run("third")
            messages = session.messages

    path, compacted = requests[2]
    assert path.endswith("/responses/compact")
    assert [entry["role"] for entry in compacted["input"]] == ["system", "user", "assistant"]
    _, continued = requests[3]
    window = continued["input"]
    position = window.index(item)
    assert "first" not in json.dumps(window)
    assert [entry["role"] for entry in window[position + 1 :]] == ["user", "assistant", "user"]

    def read(history, _info):
        sent = ModelMessagesTypeAdapter.dump_json(history).decode()
        assert "only the model that wrote it can read" in sent and "opaque" not in sent
        return NativeResponse([NativeTextPart("ok")])

    response = await PydanticAIModel(FunctionModel(read)).request(ModelRequest(messages))
    assert response.message.text == "ok"


async def test_native_compaction_on_claude_returns_a_summary_other_models_can_read():
    pytest.importorskip("anthropic")
    import httpx2

    bodies = []
    block = {"type": "compaction", "content": "The goal is X.", "signature": "signed"}

    def respond(request):
        body = json.loads(request.content)
        bodies.append(body)
        content = block if "compaction" in body else {"type": "text", "text": "ok"}
        message = {
            "id": "msg",
            "type": "message",
            "role": "assistant",
            "model": "claude-opus-5-5",
            "content": [content],
            "stop_reason": "compaction" if "compaction" in body else "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 1},
        }
        if not body.get("stream"):
            return httpx2.Response(200, json=message)
        started = {**message, "content": [], "stop_reason": None}
        ended = {"stop_reason": message["stop_reason"], "stop_sequence": None}
        events = [
            {"type": "message_start", "message": started},
            {"type": "content_block_start", "index": 0, "content_block": content},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": ended, "usage": {"output_tokens": 1}},
            {"type": "message_stop"},
        ]
        frames = [f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events]
        return httpx2.Response(
            200, text="".join(frames), headers={"content-type": "text/event-stream"}
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as client:
        model = PydanticAIModel(claude(client, "claude-opus-5-5"))
        assert model.supports_native_compaction
        request = ModelRequest((SystemMessage("task"), UserMessage("before")))
        compacted = await model.compact(request)
        assert compacted.message.text == "The goal is X."
        conversation = request.append_message(compacted.message)
        await model.request(conversation.append_message(UserMessage("go")))
    assert bodies[0]["compaction"] == {"type": "summarize"}
    replayed = json.dumps(bodies[1]["messages"])
    assert "signed" in replayed and "The goal is X." in replayed
    assert "before" not in replayed


async def test_models_without_native_compaction_refuse_the_request():
    model = PydanticAIModel("test")
    assert not model.supports_native_compaction
    with pytest.raises(ConfigError, match="cannot compact"):
        await model.compact(ModelRequest((UserMessage("hi"),)))


async def test_responses_phases_survive_request_stream_and_signed_history():
    pytest.importorskip("openai")
    import httpx2
    from pydantic_ai.models.openai import OpenAIResponsesModel
    from pydantic_ai.providers.openai import OpenAIProvider

    response = _openai_response("checking")
    first = response["output"][0]
    first["phase"] = "commentary"
    second = {
        **first,
        "id": "answer",
        "phase": "final_answer",
        "content": [{"type": "output_text", "text": "done", "annotations": []}],
    }
    response["output"].append(second)
    bodies = []

    def respond(request):
        body = json.loads(request.content)
        bodies.append(body)
        if not body.get("stream"):
            return httpx2.Response(200, json=response)
        sse = _responses_sse(response)
        return httpx2.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    request = ModelRequest((UserMessage("work"),))
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as client:
        provider = OpenAIProvider(api_key="test", http_client=client)
        model = PydanticAIModel(OpenAIResponsesModel("gpt-6.1-terra", provider=provider))
        completed = (await model.request(request)).message
        async with model.stream(request) as stream:
            deltas = [(chunk.text_part, chunk.text) async for chunk in stream if chunk.text]
            streamed = stream.response().message
        progress = TextPartRef(0, TextPurpose.PROGRESS)
        answer = TextPartRef(1, TextPurpose.ANSWER)
        assert deltas == [(progress, "ch"), (progress, "ecking"), (answer, "do"), (answer, "ne")]
        assert (
            streamed.content
            == completed.content
            == (
                AssistantTextPart("checking", ref=progress),
                AssistantTextPart("done", ref=answer),
            )
        )
        assert streamed.answer_text == completed.answer_text == "done"
        state = completed.provider_state
        assert state is not None
        assert state.version == 2
        legacy = replace(
            completed, content="checkingdone", provider_state=replace(state, version=1)
        )
        await model.request(ModelRequest((legacy, UserMessage("continue"))))
        replayed = [
            item["phase"] for item in bodies[-1]["input"] if item.get("role") == "assistant"
        ]
        assert replayed == ["commentary", "final_answer"]
        await model.request(
            ModelRequest((replace(completed, provider_state=None), UserMessage("continue")))
        )
        assert [
            item["phase"] for item in bodies[-1]["input"] if item.get("role") == "assistant"
        ] == replayed
        edited = replace(completed, content="checkingdone")
        with pytest.raises(InvalidRequest, match="differs from its provider state"):
            await model.request(ModelRequest((edited,)))


async def test_other_transports_preserve_text_boundaries_and_own_their_phase_metadata():
    def respond(messages, info):
        return native.ModelResponse(
            [
                native.TextPart(
                    "first", provider_name="other", provider_details={"phase": "commentary"}
                ),
                native.TextPart("second"),
            ]
        )

    model = PydanticAIModel(FunctionModel(respond))
    message = (await model.request(ModelRequest((UserMessage("work"),)))).message
    assert message.content == (
        AssistantTextPart("first", ref=TextPartRef(0)),
        AssistantTextPart("second", ref=TextPartRef(1)),
    )
    assert message.answer_text == "first\nsecond"


def _calculator_response(step):
    response = _openai_response("done")
    response["id"] = f"resp_{step}"
    if step <= 2:
        response["output"] = [
            {
                "type": "function_call",
                "name": "add",
                "arguments": json.dumps({"a": 1, "b": step}),
                "id": f"fc_{step}",
                "call_id": f"call_{step}",
                "status": "completed",
            }
        ]
    return response


async def test_responses_auto_continues_tools_and_reopened_history():
    pytest.importorskip("openai")
    import httpx2
    from pydantic_ai.models.openai import OpenAIResponsesModel
    from pydantic_ai.providers.openai import OpenAIProvider

    bodies = []

    def respond(request):
        bodies.append(json.loads(request.content))
        return httpx2.Response(
            200,
            text=_responses_sse(_calculator_response(len(bodies))),
            headers={"content-type": "text/event-stream"},
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as client:
        provider = OpenAIProvider(api_key="test", http_client=client)
        model = PydanticAIModel(
            OpenAIResponsesModel("gpt-6.1-terra", provider=provider),
            settings=GenerationSettings(provider_options={"openai_previous_response_id": "auto"}),
        )
        agent = Agent(model=model, instructions="Calculate.", plugins=[Calculator()])
        async with agent.session() as session:
            await session.run("add")
            state = SessionState.from_json(session.state().to_json())
        async with agent.session(state=state) as session:
            await session.run("again")
        async with agent.session(state=state) as session:
            history = session.messages
            for prefix in [
                (UserMessage("edited"), *history[1:]),
                (SystemMessage("summary"), history[-1]),
            ]:
                async with model.stream(ModelRequest((*prefix, UserMessage("next")))) as stream:
                    async for _ in stream:
                        pass

    assert [body.get("previous_response_id") for body in bodies] == [
        None,
        "resp_1",
        "resp_2",
        "resp_3",
        None,
        None,
    ]
    for step, body in enumerate(bodies[1:3], start=1):
        assert body["input"] == [
            {"type": "function_call_output", "call_id": f"call_{step}", "output": str(step + 1)}
        ]
    assert bodies[3]["input"] == [{"role": "user", "content": "again"}]
    assert bodies[4]["input"][0]["content"] == "edited"
    assert bodies[5]["input"][0]["content"] == "summary"


async def test_responses_websocket_session_lifetime_and_continuation():
    pytest.importorskip("openai")
    pytest.importorskip("websockets")
    from pydantic_ai.models.openai import OpenAIResponsesModel, OpenAIResponsesModelSettings
    from pydantic_ai.providers.openai import OpenAIProvider
    from websockets.asyncio.server import serve

    bodies = []
    connections = []

    async def respond(socket):
        connections.append(socket)
        async for frame in socket:
            bodies.append(json.loads(frame))
            response = _calculator_response(len(bodies))
            response["store"] = len(bodies) != 7
            if len(bodies) == 4:
                response["output"] = [
                    {
                        "type": "function_call",
                        "name": "delegate",
                        "arguments": json.dumps({"agent": "child", "task": "independent"}),
                        "id": "fc_4",
                        "call_id": "call_4",
                        "status": "completed",
                    }
                ]
            if len(bodies) == 3:
                response["output"].insert(
                    0, {"type": "compaction", "id": "cmp_1", "encrypted_content": "opaque"}
                )
            for packet in _responses_frames(response):
                await socket.send(packet)

    async with serve(respond, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        provider = OpenAIProvider(api_key="test", base_url=f"http://127.0.0.1:{port}/v1")
        model = PydanticAIModel(
            OpenAIResponsesModel(
                "gpt-6.1-terra",
                provider=provider,
                settings=OpenAIResponsesModelSettings(openai_transport="websocket"),
            )
        )
        agent = Agent(
            model=model,
            instructions="Calculate.",
            plugins=[Calculator(), Subagents({"child": Agent(model=model)})],
            context=Context(compaction=ServerSideCompaction(threshold_tokens=8000)),
        )
        async with asyncio.timeout(15):
            async with agent.session() as session:
                await session.run("add")
                await session.run("again")
                assert len(connections) == 1
                assert len(session.children) == 1
                await connections[0].close()
                await session.run("reconnect")
                assert len(connections) == 2
                state = SessionState.from_json(session.state().to_json())
            await connections[-1].wait_closed()
            async with agent.session(state=state) as session:
                await session.run("resume")
    assert len(connections) == 3
    assert [body.get("previous_response_id") for body in bodies] == [
        None,
        "resp_1",
        "resp_2",
        "resp_3",
        None,
        "resp_4",
        "resp_6",
        None,
    ]
    assert [len(body["input"]) for body in bodies[:4]] == [2, 1, 1, 1]
    assert "independent" in str(bodies[4]["input"])
    assert "Calculate." not in str(bodies[4]["input"])
    assert len(bodies[5]["input"]) == len(bodies[6]["input"]) == 1
    assert len(bodies[7]["input"]) > 1
    assert bodies[3]["input"] == [{"role": "user", "content": "again"}]
