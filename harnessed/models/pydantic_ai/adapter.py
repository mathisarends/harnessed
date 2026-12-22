from __future__ import annotations

import json
from collections.abc import AsyncGenerator, AsyncIterator, Iterator, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, replace
from types import MappingProxyType, TracebackType
from typing import TYPE_CHECKING, Any, Self

from harnessed.errors import ConfigError, LifecycleError
from harnessed.models.messages import TextPartRef
from harnessed.models.model import (
    GenerationSettings,
    ModelChunk,
    ModelInfo,
    ModelRequest,
    ModelResponse,
    ModelStream,
    ModelUsage,
    ToolArgumentsMode,
    ToolCallDelta,
    ToolCallStart,
    resolve_request_settings,
)
from harnessed.models.values import JSONValue, to_dict

from .caching import CacheLayout
from .conversion import (
    history,
    model_response,
    model_usage,
    provider_error,
    request_parameters,
    server_window,
    text_part_ref,
    tool_call,
)
from .tool_choice import tool_choice, without_requirement

if TYPE_CHECKING:
    from pydantic_ai import ModelMessage as NativeMessage
    from pydantic_ai import ModelResponse as NativeResponse
    from pydantic_ai import ModelSettings as NativeSettings
    from pydantic_ai import PartDeltaEvent, PartStartEvent, ToolCallPartDelta
    from pydantic_ai.models import Model as NativeModel
    from pydantic_ai.models import ModelRequestParameters, StreamedResponse
    from pydantic_ai.models.openai import OpenAIResponsesModel
    from pydantic_ai.native_tools import AbstractNativeTool


class PydanticAIModel:
    def __init__(
        self,
        model: str | NativeModel,
        *,
        settings: GenerationSettings | None = None,
        context_window: int | None = None,
        native_tools: Sequence[AbstractNativeTool] = (),
    ) -> None:
        self._native = _resolve_model(model)
        _validate_context_window(context_window)
        self.native_tools = _native_tools(native_tools)
        self._generation_settings = _generation_settings(self._native, settings)
        self._responses_model = _openai_responses(self._native)
        self._info = _model_info(
            self._native,
            context_window=context_window,
            responses_api=self._responses_model is not None,
        )

    async def __aenter__(self) -> Self:
        await self._native.__aenter__()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> bool | None:
        return await self._native.__aexit__(exc_type, exc_val, exc_tb)

    @property
    def info(self) -> ModelInfo:
        return self._info

    @property
    def settings(self) -> GenerationSettings:
        return self._generation_settings

    @property
    def supports_server_compaction(self) -> bool:
        if self._responses_model is None:
            return False
        unsupported = self._responses_model.profile.get("openai_unsupported_model_settings", ())
        return "openai_context_management" not in unsupported

    def prepare_server_compaction(
        self, request: ModelRequest, *, threshold_tokens: int
    ) -> ModelRequest:
        if not self.supports_server_compaction:
            raise ConfigError("ServerSideCompaction requires a compatible OpenAI Responses model")
        options = request.settings.provider_options
        if "openai_context_management" in options:
            raise ConfigError("Choose ServerSideCompaction or openai_context_management")
        management = [{"type": "compaction", "compact_threshold": threshold_tokens}]
        settings = replace(
            request.settings,
            provider_options={**options, "openai_context_management": management},
        )
        chained = options.get("openai_previous_response_id") or options.get(
            "openai_conversation_id"
        )
        if not chained and options.get("openai_transport") != "websocket":
            request = server_window(request, self.info, self._native)
        return replace(request, settings=settings)

    async def request(self, request: ModelRequest) -> ModelResponse:
        try:
            async with self:
                native = await self._respond(request)
                return model_response(
                    native, self.info, responses_api=self._responses_model is not None
                )
        except Exception as error:
            mapped = provider_error(error)
            if mapped is not None:
                raise mapped from error
            raise

    async def _respond(self, request: ModelRequest) -> NativeResponse:
        from pydantic_ai import ModelAPIError, UserError

        try:
            return await self._model_request(request)
        except (UserError, ModelAPIError) as error:
            relaxed = without_requirement(request, error)
            if relaxed is None:
                raise
        return await self._model_request(relaxed)

    async def _model_request(self, request: ModelRequest) -> NativeResponse:
        from pydantic_ai.direct import model_request

        return await model_request(
            self._native,
            self._history(request),
            model_settings=self._settings(request),
            model_request_parameters=self._parameters(request),
            instrument=False,
        )

    async def _open_stream(self, stack: AsyncExitStack, request: ModelRequest) -> StreamedResponse:
        from pydantic_ai import ModelAPIError, UserError

        try:
            return await stack.enter_async_context(self._model_stream(request))
        except (UserError, ModelAPIError) as error:
            relaxed = without_requirement(request, error)
            if relaxed is None:
                raise
        return await stack.enter_async_context(self._model_stream(relaxed))

    def _model_stream(self, request: ModelRequest) -> AbstractAsyncContextManager[StreamedResponse]:
        from pydantic_ai.direct import model_request_stream

        return model_request_stream(
            self._native,
            self._history(request),
            model_settings=self._settings(request),
            model_request_parameters=self._parameters(request),
            instrument=False,
        )

    def _settings(self, request: ModelRequest) -> NativeSettings:
        effective = resolve_request_settings(request, self.settings).settings
        settings = to_dict(effective.provider_options)
        cache = CacheLayout.of(request, effective.provider_options).setting
        if cache is not None:
            settings["cache"] = cache
        if effective.max_tokens is not None:
            settings["max_tokens"] = effective.max_tokens
        if effective.temperature is not None:
            settings["temperature"] = effective.temperature
        choice = tool_choice(request.tool_requirement)
        if choice is not None:
            settings["tool_choice"] = choice
        return settings

    def _history(self, request: ModelRequest) -> list[NativeMessage]:
        options = resolve_request_settings(request, self.settings).settings.provider_options
        messages = history(
            request,
            self.info,
            CacheLayout.of(request, options),
            responses_api=self._responses_model is not None,
        )
        return self._native.prepare_messages(messages, self._parameters(request))

    def _parameters(self, request: ModelRequest) -> ModelRequestParameters:
        return request_parameters(
            request,
            native_output=self.info.supports_structured_output,
            native_tools=self.native_tools,
        )

    @asynccontextmanager
    async def stream(self, request: ModelRequest) -> AsyncGenerator[ModelStream, None]:
        try:
            async with self, AsyncExitStack() as stack:
                native = await self._open_stream(stack, request)
                yield _Stream(native, self.info, responses_api=self._responses_model is not None)
        except Exception as error:
            mapped = provider_error(error)
            if mapped is not None:
                raise mapped from error
            raise


def _resolve_model(model: str | NativeModel) -> NativeModel:
    try:
        from pydantic_ai.models import infer_model
    except ImportError as exc:
        raise ConfigError(
            f"Install the provider extra: uv add 'harnessed[{_extra(model)}]'"
        ) from exc
    try:
        return infer_model(model)
    except ImportError as exc:
        raise ConfigError(
            f"Install the provider extra: uv add 'harnessed[{_extra(model)}]'"
        ) from exc
    except Exception as exc:
        raise ConfigError(f"Unable to configure model: {exc}") from exc


def _validate_context_window(context_window: int | None) -> None:
    if context_window is not None and (type(context_window) is not int or context_window < 1):
        raise ConfigError("context_window must be a positive integer")


def _openai_responses(model: NativeModel) -> OpenAIResponsesModel | None:
    try:
        from pydantic_ai.models.openai import OpenAIResponsesModel
    except ImportError:
        return None
    return model if isinstance(model, OpenAIResponsesModel) else None


def _native_tools(tools: Sequence[AbstractNativeTool]) -> tuple[AbstractNativeTool, ...]:
    from pydantic_ai.native_tools import AbstractNativeTool

    if isinstance(tools, AbstractNativeTool) or not all(
        isinstance(item, AbstractNativeTool) for item in tools
    ):
        raise ConfigError("native_tools must be a sequence of PydanticAI native tools")
    return tuple(tools)


def _generation_settings(
    model: NativeModel, settings: GenerationSettings | None
) -> GenerationSettings:
    defaults = model.settings
    if defaults is None:
        defaults = {}
    native_settings = dict(defaults)
    provider_options = {
        key: value
        for key, value in native_settings.items()
        if key not in ("max_tokens", "temperature")
    }
    configured = GenerationSettings(
        max_tokens=defaults.get("max_tokens"),
        temperature=defaults.get("temperature"),
        provider_options=provider_options,
    )
    return configured.override(settings)


def _model_info(
    model: NativeModel, *, context_window: int | None, responses_api: bool
) -> ModelInfo:
    profile = model.profile
    provides_hints = (
        responses_api
        and model.tool_deferral_mode == "with_tool_search"
        and any(tool.kind == "tool_search" for tool in profile.get("supported_native_tools", ()))
    )
    return ModelInfo(
        name=model.model_name,
        provider=model.system,
        context_window=(
            context_window if context_window is not None else profile.get("context_window")
        ),
        supports_images=bool(profile.get("supports_image_input")),
        supports_structured_output=bool(profile.get("supports_json_schema_output")),
        provides_tool_search_hints=provides_hints,
    )


def _extra(model: object) -> str:
    provider = model.split(":", 1)[0] if isinstance(model, str) else "openai"
    if provider == "anthropic":
        return "anthropic"
    if provider in ("google", "google-gla", "google-vertex"):
        return "google"
    return "openai"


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


class _Stream:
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
            preview = _ToolPreview(part.tool_name, part.tool_call_id)
            previews[event.index] = preview
            yield ModelChunk(
                tool_call_start=ToolCallStart(event.index, preview.name, preview.call_id)
            )
            args = part.args
            if args is None:
                return
            if isinstance(args, str):
                arguments = args
                mode = ToolArgumentsMode.APPEND
            else:
                preview = replace(preview, arguments=args)
                previews[event.index] = preview
                arguments = json.dumps(to_dict(preview.arguments), ensure_ascii=False)
                mode = ToolArgumentsMode.REPLACE
            yield ModelChunk(
                tool_call_delta=ToolCallDelta(
                    event.index, arguments, preview.name, preview.call_id, mode
                )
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
            preview = previews.get(event.index)
            if preview is None:
                return
            preview = preview.advance(delta)
            previews[event.index] = preview
            if isinstance(delta.args_delta, dict):
                arguments = json.dumps(to_dict(preview.arguments), ensure_ascii=False)
                mode = ToolArgumentsMode.REPLACE
            else:
                arguments = delta.args_delta or ""
                mode = ToolArgumentsMode.APPEND
            yield ModelChunk(
                tool_call_delta=ToolCallDelta(
                    event.index, arguments, preview.name, preview.call_id, mode
                )
            )
