from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator, Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Self

from harnessed.errors import LifecycleError
from harnessed.models.messages import TextPartRef
from harnessed.models.model import (
    ModelChunk,
    ModelInfo,
    ModelResponse,
    ModelUsage,
    ToolArgumentsMode,
    ToolCallDelta,
    ToolCallStart,
)
from harnessed.models.values import JSONValue, to_dict

from .conversion import model_response, model_usage, text_part_ref, tool_call

if TYPE_CHECKING:
    from pydantic_ai import PartDeltaEvent, PartStartEvent, ToolCallPart, ToolCallPartDelta
    from pydantic_ai.models import StreamedResponse


@dataclass(frozen=True, slots=True)
class _ToolPreview:
    name: str
    call_id: str | None
    arguments: Mapping[str, JSONValue] | None = None

    def __post_init__(self) -> None:
        if self.arguments is not None:
            object.__setattr__(self, "arguments", MappingProxyType(dict(self.arguments)))

    def advance(self, delta: ToolCallPartDelta) -> _ToolPreview:
        arguments = self.arguments
        if isinstance(delta.args_delta, dict):
            arguments = {**(arguments or {}), **delta.args_delta}
        return replace(
            self,
            name=self.name + (delta.tool_name_delta or ""),
            call_id=self.call_id if delta.tool_call_id is None else delta.tool_call_id,
            arguments=arguments,
        )


class NativeStream:
    def __init__(self, stream: StreamedResponse, info: ModelInfo, *, responses_api: bool) -> None:
        self._responses_api = responses_api
        self._native = stream
        self._info = info
        self._response: ModelResponse | None = None
        self._iterator = self._chunks()

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> ModelChunk:
        return await anext(self._iterator)

    @property
    def usage(self) -> ModelUsage | None:
        usage = self._native.usage
        return model_usage(usage) if usage.has_values() else None

    def response(self) -> ModelResponse:
        if self._response is None:
            raise LifecycleError("The model stream must finish before reading its response")
        return self._response

    async def _chunks(self) -> AsyncIterator[ModelChunk]:
        from pydantic_ai import messages as native

        previews: dict[int, _ToolPreview] = {}
        next_index = 0
        ordered = True
        text_part = _ReferenceTextPart(responses_api=self._responses_api)
        async for event in self._native:
            match event:
                case native.PartStartEvent():
                    ordered = ordered and event.index == next_index
                    next_index += 1
                    for chunk in _start_chunks(event, previews, text_part):
                        yield chunk
                case native.PartEndEvent(part=native.ToolCallPart() as part) if ordered:
                    if event.next_part_kind is not None:
                        yield ModelChunk(tool_call_candidate=tool_call(part))
                case native.PartDeltaEvent():
                    for chunk in _delta_chunks(event, previews, text_part):
                        yield chunk
                case _:
                    pass
        self._response = response = model_response(
            self._native.get(), self._info, responses_api=self._responses_api
        )
        for call in response.message.tool_calls:
            yield ModelChunk(tool_call=call)
        yield ModelChunk(usage=response.usage, stop_reason=response.stop_reason)


class _ReferenceTextPart:
    def __init__(self, *, responses_api: bool) -> None:
        self._responses_api = responses_api
        self._refs: dict[int, TextPartRef] = {}

    def __call__(
        self, index: int, details: dict[str, Any] | None, *, start: bool = False
    ) -> TextPartRef:
        if start or details is not None:
            ref = text_part_ref(index, details, responses_api=self._responses_api)
            if start or ref.purpose is not None:
                self._refs[index] = ref
        return self._refs[index]


def _start_chunks(
    event: PartStartEvent, previews: dict[int, _ToolPreview], text_part: _ReferenceTextPart
) -> Iterator[ModelChunk]:
    from pydantic_ai import messages as native

    previews.pop(event.index, None)
    part = event.part
    match part:
        case native.TextPart():
            ref = text_part(event.index, part.provider_details, start=True)
            yield ModelChunk(text=part.content, text_part=ref)
        case native.ThinkingPart():
            yield ModelChunk(reasoning=part.content)
        case native.ToolCallPart():
            yield from _start_tool_call(event.index, part, previews)


def _start_tool_call(
    index: int, part: ToolCallPart, previews: dict[int, _ToolPreview]
) -> Iterator[ModelChunk]:
    preview = _ToolPreview(part.tool_name, part.tool_call_id)
    previews[index] = preview
    yield ModelChunk(tool_call_start=ToolCallStart(index, preview.name, preview.call_id))
    args = part.args
    if args is None:
        return
    if isinstance(args, str):
        arguments = args
        mode = ToolArgumentsMode.APPEND
    else:
        preview = replace(preview, arguments=args)
        previews[index] = preview
        arguments = json.dumps(to_dict(preview.arguments), ensure_ascii=False)
        mode = ToolArgumentsMode.REPLACE
    yield ModelChunk(
        tool_call_delta=ToolCallDelta(index, arguments, preview.name, preview.call_id, mode)
    )


def _delta_chunks(
    event: PartDeltaEvent, previews: dict[int, _ToolPreview], text_part: _ReferenceTextPart
) -> Iterator[ModelChunk]:
    from pydantic_ai import messages as native

    delta = event.delta
    match delta:
        case native.TextPartDelta():
            ref = text_part(event.index, delta.provider_details)
            yield ModelChunk(text=delta.content_delta, text_part=ref)
        case native.ThinkingPartDelta() if delta.content_delta:
            yield ModelChunk(reasoning=delta.content_delta)
        case native.ToolCallPartDelta():
            yield from _advance_tool_call(event.index, delta, previews)


def _advance_tool_call(
    index: int, delta: ToolCallPartDelta, previews: dict[int, _ToolPreview]
) -> Iterator[ModelChunk]:
    preview = previews.get(index)
    if preview is None:
        return
    preview = preview.advance(delta)
    previews[index] = preview
    if isinstance(delta.args_delta, dict):
        arguments = json.dumps(to_dict(preview.arguments), ensure_ascii=False)
        mode = ToolArgumentsMode.REPLACE
    else:
        arguments = delta.args_delta or ""
        mode = ToolArgumentsMode.APPEND
    yield ModelChunk(
        tool_call_delta=ToolCallDelta(index, arguments, preview.name, preview.call_id, mode)
    )
