import json

import pytest

pytest.importorskip("anthropic")

from harnessed.models import (
    AssistantMessage,
    GenerationSettings,
    ModelRequest,
    SystemMessage,
    ToolDefinition,
    UserMessage,
)
from harnessed.models.pydantic_ai import PydanticAIModel
from tests._anthropic import anthropic_client, claude

FIVE_MINUTES = {"type": "ephemeral", "ttl": "5m"}
OPENING = (SystemMessage("Fixed."), UserMessage("first"), AssistantMessage("one"))
LOOKUP = ToolDefinition(
    "lookup", "Look something up.", {"type": "object", "properties": {}, "required": []}
)

INLINE_SYSTEM = "claude-opus-5-5"
TAGGED_SYSTEM = "claude-sonnet-4-6"


async def body_of(request: ModelRequest, *, name: str = INLINE_SYSTEM) -> dict[str, object]:
    bodies: list[dict[str, object]] = []
    async with anthropic_client(bodies) as client:
        await PydanticAIModel(claude(client, name)).request(request)
    (body,) = bodies
    return body


def cached_texts(body) -> list[str]:
    blocks = [*body["system"], *(block for m in body["messages"] for block in m["content"])]
    return [block["text"] for block in blocks if "cache_control" in block]


async def test_claude_caches_tools_instructions_and_conversation_by_default():
    body = await body_of(ModelRequest((*OPENING, UserMessage("second")), (LOOKUP,)))

    assert body["cache_control"] == FIVE_MINUTES
    assert body["tools"][-1]["cache_control"] == FIVE_MINUTES
    assert cached_texts(body) == ["Fixed."]


@pytest.mark.parametrize(
    ("options", "cached"),
    [
        pytest.param({"cache": False}, [], id="off"),
        pytest.param({"anthropic_cache_instructions": True}, ["Fixed."], id="provider-setting"),
    ],
)
async def test_an_application_cache_setting_replaces_the_default(options, cached):
    settings = GenerationSettings(provider_options=options)
    request = ModelRequest(
        (*OPENING, UserMessage("second"), UserMessage("page")), settings=settings, stable_messages=4
    )

    body = await body_of(request)

    assert "cache_control" not in body
    assert cached_texts(body) == cached


async def test_the_cache_ends_before_a_user_message_the_next_request_drops():
    messages = (*OPENING, UserMessage("second"), UserMessage("page"))

    body = await body_of(ModelRequest(messages, stable_messages=4))

    assert "cache_control" not in body
    assert cached_texts(body) == ["Fixed.", "second"]


async def test_the_cache_ends_before_a_reminder_the_next_request_drops():
    messages = (*OPENING, UserMessage("second"), SystemMessage("Budget low."))

    body = await body_of(ModelRequest(messages, stable_messages=4), name=TAGGED_SYSTEM)

    assert cached_texts(body)[-1] == "second"
    assert "Budget low." in body["messages"][-1]["content"][-1]["text"]


async def test_only_the_instructions_are_cached_when_the_conversation_is_replaced():
    body = await body_of(ModelRequest((*OPENING, UserMessage("second")), stable_messages=1))

    assert "cache_control" not in body
    assert cached_texts(body) == ["Fixed."]


@pytest.mark.parametrize("name", [INLINE_SYSTEM, TAGGED_SYSTEM])
async def test_a_later_system_message_leaves_the_start_of_the_request_unchanged(name):
    before = await body_of(ModelRequest(OPENING), name=name)
    update = SystemMessage("Extra guidance.")

    after = await body_of(ModelRequest((*OPENING, update, UserMessage("second"))), name=name)

    assert after["system"] == before["system"]
    assert after["messages"][: len(before["messages"])] == before["messages"]
    assert "Extra guidance." in json.dumps(after["messages"][len(before["messages"]) :])
