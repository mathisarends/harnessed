import json
import logging
from dataclasses import replace

import pytest

from harnessed.models import (
    ModelRequest,
    ToolDefinition,
    ToolRequirement,
    UserMessage,
)

pytest.importorskip("pydantic_ai")

from pydantic_ai import messages as native
from pydantic_ai.models.function import FunctionModel

from harnessed import Agent, FinalStepPolicy, Limits, Plugin, hook, tool
from harnessed.hooks import PrepareRequest, TurnStopping
from harnessed.models.pydantic_ai import PydanticAIModel

LOOKUP = ToolDefinition(
    "lookup", "Look something up.", {"type": "object", "properties": {}, "required": []}
)
WRITE = ToolDefinition(
    "write", "Write something down.", {"type": "object", "properties": {}, "required": []}
)


class Notes(Plugin):
    @tool
    async def lookup(self) -> str:
        return "found"


class RequireLookup(Plugin):
    @hook(PrepareRequest)
    async def _require(self, event, next_):
        request = await next_()
        return replace(request, tool_requirement=ToolRequirement.tool("lookup"))


@pytest.mark.parametrize(
    ("requirement", "choice"),
    [
        (ToolRequirement.auto(), None),
        (ToolRequirement.any_tool(), "required"),
        (ToolRequirement.no_tool(), "none"),
        (ToolRequirement.tool("lookup"), ["lookup"]),
    ],
)
async def test_requirements_reach_pydantic_ai_as_its_tool_choice(requirement, choice):
    seen = []

    def respond(messages, info):
        seen.append((info.model_settings or {}).get("tool_choice"))
        return native.ModelResponse([native.TextPart("ok")])

    request = ModelRequest((UserMessage("hi"),), (LOOKUP, WRITE), tool_requirement=requirement)
    await PydanticAIModel(FunctionModel(respond)).request(request)
    assert seen == [choice]


async def test_openai_preserves_the_tool_list_for_forced_and_disabled_calls():
    pytest.importorskip("openai")
    import httpx2
    from pydantic_ai.models.openai import OpenAIChatModel
    from pydantic_ai.providers.openai import OpenAIProvider

    bodies = []

    def respond(request):
        bodies.append(json.loads(request.content))
        return httpx2.Response(200, json=_openai_completion())

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as client:
        model = PydanticAIModel(
            OpenAIChatModel("gpt-5", provider=OpenAIProvider(api_key="test", http_client=client))
        )
        request = ModelRequest((UserMessage("hi"),), (LOOKUP, WRITE))
        await model.request(request)
        await model.request(replace(request, tool_requirement=ToolRequirement.tool("lookup")))
        await model.request(replace(request, tool_requirement=ToolRequirement.no_tool()))

    assert bodies[0]["tool_choice"] == "auto"
    assert bodies[1]["tool_choice"] == {"type": "function", "function": {"name": "lookup"}}
    assert bodies[2]["tool_choice"] == "none"
    assert bodies[0]["tools"] == bodies[1]["tools"] == bodies[2]["tools"]


async def test_anthropic_summary_preserves_tools_system_and_the_message_prefix():
    bodies = []
    async with _anthropic_client(bodies) as client:
        agent = Agent(
            model=PydanticAIModel(_opus(client)),
            instructions="Keep these instructions stable.",
            limits=Limits(max_steps=2, final_step=FinalStepPolicy.SUMMARIZE),
            plugins=[Notes()],
        )
        async with agent.session() as session:
            session.scope.on(TurnStopping, lambda event: True)
            result = await session.run("Look it up")

    assert result.text == "ok"
    first, final = bodies
    assert first["tools"] and first["tools"] == final["tools"]
    assert first["system"] == final["system"]
    assert final["messages"][: len(first["messages"])] == first["messages"]
    assert "final available step" in str(final["messages"][-1])
    assert final["tool_choice"] == {"type": "none"}


async def test_a_model_that_cannot_force_a_call_receives_the_request_without_it(caplog):
    bodies = []
    async with _anthropic_client(bodies) as client:
        model = PydanticAIModel(_opus(client))
        request = ModelRequest(
            (UserMessage("hi"),), (LOOKUP, WRITE), tool_requirement=ToolRequirement.tool("lookup")
        )
        with caplog.at_level(logging.WARNING):
            response = await model.request(request)

    assert response.message.text == "ok"
    assert len(bodies) == 1
    assert bodies[0].get("tool_choice", {"type": "auto"}) == {"type": "auto"}
    assert [entry["name"] for entry in bodies[0]["tools"]] == ["lookup", "write"]
    assert "without the tool requirement 'tool'" in caplog.text


async def test_a_streamed_step_falls_back_the_same_way(caplog):
    bodies = []
    async with _anthropic_client(bodies) as client:
        app = Agent(model=PydanticAIModel(_opus(client)), plugins=[Notes(), RequireLookup()])
        with caplog.at_level(logging.WARNING):
            result = await app.run("Look it up")

    assert result.text == "ok"
    assert [body["stream"] for body in bodies] == [True]
    assert bodies[0].get("tool_choice", {"type": "auto"}) == {"type": "auto"}
    assert "without the tool requirement 'tool'" in caplog.text


async def test_a_provider_that_rejects_the_forced_call_receives_the_request_again(caplog):
    bodies = []

    def reject_forcing(body):
        if body.get("tool_choice", {}).get("type") in ("any", "tool"):
            return 400, {
                "type": "error",
                "error": {
                    "type": "invalid_request_error",
                    "message": 'tool_choice: type "any" is not supported for this model.',
                },
            }
        return None

    async with _anthropic_client(bodies, reject=reject_forcing) as client:
        model = PydanticAIModel(_claude(client, "claude-opus-5"))
        request = ModelRequest(
            (UserMessage("hi"),), (LOOKUP, WRITE), tool_requirement=ToolRequirement.any_tool()
        )
        with caplog.at_level(logging.WARNING):
            response = await model.request(request)

    assert response.message.text == "ok"
    assert [body.get("tool_choice", {"type": "auto"})["type"] for body in bodies] == [
        "any",
        "auto",
    ]
    assert "without the tool requirement 'any'" in caplog.text


async def test_other_refusals_are_not_retried():
    from pydantic_ai import UserError

    calls = []

    def respond(messages, info):
        calls.append(info.model_settings)
        raise UserError("unrelated")

    request = ModelRequest((UserMessage("hi"),), (LOOKUP,))
    with pytest.raises(UserError, match="unrelated"):
        await PydanticAIModel(FunctionModel(respond)).request(request)
    assert len(calls) == 1


def _opus(client):
    return _claude(client, "claude-opus-5-5")


def _claude(client, name):
    pytest.importorskip("anthropic")
    from pydantic_ai.models.anthropic import AnthropicModel
    from pydantic_ai.providers.anthropic import AnthropicProvider

    return AnthropicModel(name, provider=AnthropicProvider(api_key="test", http_client=client))


def _anthropic_client(bodies, *, reject=lambda body: None):
    import httpx2

    def respond(request):
        body = json.loads(request.content)
        bodies.append(body)
        rejection = reject(body)
        if rejection is not None:
            status, error = rejection
            return httpx2.Response(status, json=error)
        if body.get("stream"):
            return httpx2.Response(
                200, text=_anthropic_sse(), headers={"content-type": "text/event-stream"}
            )
        return httpx2.Response(200, json=_anthropic_message())

    return httpx2.AsyncClient(transport=httpx2.MockTransport(respond))


def _anthropic_message():
    return {
        "id": "msg",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "content": [{"type": "text", "text": "ok"}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 10, "output_tokens": 1},
    }


def _anthropic_sse():
    start = {**_anthropic_message(), "content": [], "stop_reason": None}
    events = [
        ("message_start", {"type": "message_start", "message": start}),
        (
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "ok"},
            },
        ),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        (
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                "usage": {"output_tokens": 1},
            },
        ),
        ("message_stop", {"type": "message_stop"}),
    ]
    return "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events)


def _openai_completion():
    return {
        "id": "response",
        "object": "chat.completion",
        "created": 0,
        "model": "gpt-5",
        "choices": [
            {"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 1, "total_tokens": 11},
    }
