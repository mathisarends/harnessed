from __future__ import annotations

import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, NamedTuple

import pytest

if TYPE_CHECKING:
    import httpx2
    from pydantic_ai.models.anthropic import AnthropicModel

type Body = dict[str, Any]


class Rejection(NamedTuple):
    status: int
    error: Body


def _accept(body: Body) -> Rejection | None:
    return None


def claude(client: httpx2.AsyncClient, name: str) -> AnthropicModel:
    pytest.importorskip("anthropic")
    from pydantic_ai.models.anthropic import AnthropicModel
    from pydantic_ai.providers.anthropic import AnthropicProvider

    return AnthropicModel(name, provider=AnthropicProvider(api_key="test", http_client=client))


def anthropic_client(
    bodies: list[Body], *, reject: Callable[[Body], Rejection | None] = _accept
) -> httpx2.AsyncClient:
    import httpx2

    def respond(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        bodies.append(body)
        rejection = reject(body)
        if rejection is not None:
            return httpx2.Response(rejection.status, json=rejection.error)
        if body.get("stream"):
            return httpx2.Response(
                200, text=_anthropic_sse(), headers={"content-type": "text/event-stream"}
            )
        return httpx2.Response(200, json=_anthropic_message())

    return httpx2.AsyncClient(transport=httpx2.MockTransport(respond))


def _anthropic_message() -> Body:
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


def _anthropic_sse() -> str:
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
