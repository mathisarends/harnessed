from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, NamedTuple

from harnessed.errors import ConfigError
from harnessed.models import Message, Role, TextPart, ToolMessage, UserMessage

if TYPE_CHECKING:
    from pydantic_ai.realtime.codec import RealtimeInput


class Delivery(NamedTuple):
    """What one step sends to the provider's conversation.

    ``context`` joins the conversation without asking for a response. Each of
    ``solicits`` asks for one, which the provider answers together: the last
    user text, or every tool result of a response. Without either, ``turn``
    names the spoken turn whose reply the provider started on its own.
    """

    context: tuple[RealtimeInput, ...]
    solicits: tuple[RealtimeInput, ...]
    turn: str | None


def plan_delivery(new: Sequence[Message], *, spoken: Callable[[str], str | None]) -> Delivery:
    """Plan the sends for messages the conversation lacks; ``spoken`` names their turns.

    A step that answers tool calls sends its user texts as context first, so
    the response to the results sees them.
    """
    from pydantic_ai.realtime.codec import TextContext, ToolResult

    context: list[RealtimeInput] = []
    texts: list[str] = []
    results: list[RealtimeInput] = []
    turn: str | None = None
    for message in new:
        match message.role:
            case Role.SYSTEM:
                context.append(TextContext(message.text))
            case Role.TOOL if isinstance(message, ToolMessage):
                results.append(
                    ToolResult(message.tool_call_id, output=message.text, failed=message.is_error)
                )
            case Role.USER if isinstance(message, UserMessage):
                spoken_turn = spoken(message.id)
                if spoken_turn is None:
                    texts.append(_text(message))
                else:
                    turn = spoken_turn
            case _:
                # The provider wrote every assistant message itself.
                continue
    if results:
        return Delivery((*context, *map(TextContext, texts)), tuple(results), None)
    if texts:
        return Delivery((*context, *map(TextContext, texts[:-1])), (texts[-1],), None)
    return Delivery(tuple(context), (), turn)


def _text(message: UserMessage) -> str:
    if isinstance(message.content, str):
        return message.content
    if not all(isinstance(part, TextPart) for part in message.content):
        raise ConfigError("Realtime sessions send user messages as text; images are not supported")
    return message.text
