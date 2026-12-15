from __future__ import annotations

import json
from collections.abc import AsyncGenerator, AsyncIterator, Iterator, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, replace
from types import TracebackType
from typing import TYPE_CHECKING, Any, Self

from harnessed.errors import ConfigError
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
from harnessed.models.values import to_dict

from .conversion import (
    history,
    model_response,
    model_usage,
    provider_error,
    request_parameters,
    server_window,
    text_part_ref,
)
from .decisions import writes_text
from .tool_choice import tool_choice, without_requirement

if TYPE_CHECKING:
    from pydantic_ai import ModelMessage as NativeMessage
    from pydantic_ai import ModelResponse as NativeResponse
    from pydantic_ai import ModelSettings as NativeSettings
    from pydantic_ai import PartDeltaEvent, PartStartEvent
    from pydantic_ai.models import Model as NativeModel
    from pydantic_ai.models import ModelRequestParameters, StreamedResponse
    from pydantic_ai.models.openai import OpenAIResponsesModel
    from pydantic_ai.native_tools import AbstractNativeTool


class PydanticAIModel:
    """Translate the Direct API without implementing providers, HTTP or retries.

    Strings are resolved by PydanticAI. Both resolved and supplied native models
    enter their resource context for sessions and standalone requests. PydanticAI
    manages nested scopes and preserves caller-supplied clients. Provider response
    state is persisted with assistant messages so signatures and reasoning survive
    tool rounds/replay.

    ``native_tools`` forwards PydanticAI's provider-executed tools, such as
    ``WebSearchTool`` or ``CodeExecutionTool``, with every request. The provider
    runs them inside one response; their calls and results stay in the provider
    state for replay and never become harnessed tool calls.

    A model whose profile reports no text output, such as a decision model,
    answers every step with a tool call or the turn's output type. It receives
    the system prompt as instructions and needs an output type to end a turn.

    A request's ``tool_requirement`` becomes PydanticAI's ``tool_choice`` with
    the tool list unchanged. When PydanticAI or the provider rejects a request
    with a requirement, because the model cannot force a call, the request goes
    out once more without it and a warning is logged.
    """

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
        self._info = _model_info(self._native, context_window=context_window)
        self._responses_model = _openai_responses(self._native)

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
        """Ask OpenAI Responses to compact during generation, leaving model defaults intact."""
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
        if not chained:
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
        """Send a request, once more without its tool requirement if the model refuses it."""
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

    def _settings(self, request: ModelRequest) -> NativeSettings:
        effective = resolve_request_settings(request, self.settings).settings
        settings = to_dict(effective.provider_options)
        if effective.max_tokens is not None:
            settings["max_tokens"] = effective.max_tokens
        if effective.temperature is not None:
            settings["temperature"] = effective.temperature
        choice = tool_choice(request.tool_requirement)
        if choice is not None:
            settings["tool_choice"] = choice
        return settings

    def _history(self, request: ModelRequest) -> list[NativeMessage]:
        return history(
            request,
            self.info,
            responses_api=self._responses_model is not None,
            instructions_apart=not self.info.supports_text_output,
        )

    def _parameters(self, request: ModelRequest) -> ModelRequestParameters:
        return request_parameters(
            request,
            native_output=self.info.supports_structured_output,
            native_tools=self.native_tools,
            text_output=self.info.supports_text_output,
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

    async def _open_stream(self, stack: AsyncExitStack, request: ModelRequest) -> StreamedResponse:
        """Open a stream, once more without its tool requirement if the model refuses it."""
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
        # Native provider construction can fail in arbitrary SDK/application code.
        raise ConfigError(f"Unable to configure model: {exc}") from exc


def _validate_context_window(context_window: int | None) -> None:
    if context_window is not None and (type(context_window) is not int or context_window < 1):
        raise ConfigError("context_window must be a positive integer")


def _openai_responses(model: NativeModel) -> OpenAIResponsesModel | None:
    try:
        from pydantic_ai.models.openai import OpenAIResponsesModel
    except ImportError:
        # A model for another provider can run without the OpenAI extra.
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
    return GenerationSettings(
        max_tokens=defaults.get("max_tokens"),
        temperature=defaults.get("temperature"),
        provider_options=provider_options,
    ).override(settings)


def _model_info(model: NativeModel, *, context_window: int | None) -> ModelInfo:
    profile = model.profile
    return ModelInfo(
        name=model.model_name,
        provider=model.system,
        context_window=(
            context_window if context_window is not None else profile.get("context_window")
        ),
        supports_images=bool(profile.get("supports_image_input")),
        supports_structured_output=bool(profile.get("supports_json_schema_output")),
        supports_text_output=writes_text(model),
    )


def _extra(model: object) -> str:
    provider = model.split(":", 1)[0] if isinstance(model, str) else "openai"
    if provider == "anthropic":
        return "anthropic"
    if provider in ("google", "google-gla", "google-vertex"):
        return "google"
    if provider == "typesafe":
        return "typesafe"
    return "openai"


@dataclass
class _ToolPreview:
    name: str
    call_id: str | None
    arguments: dict[str, Any] | None = None


class _TextParts:
    def __init__(self, *, responses_api: bool) -> None:
        self._responses_api = responses_api
        self._refs: dict[int, TextPartRef] = {}

    def reference(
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
            raise RuntimeError("The model stream must finish before reading its response")
        return self._response

    async def _chunks(self) -> AsyncIterator[ModelChunk]:
        from pydantic_ai import messages as native

        previews: dict[int, _ToolPreview] = {}
        text_parts = _TextParts(responses_api=self._responses_api)
        async for event in self._native:
            if isinstance(event, native.PartStartEvent):
                for chunk in _start_chunks(event, previews, text_parts):
                    yield chunk
            elif isinstance(event, native.PartDeltaEvent):
                for chunk in _delta_chunks(event, previews, text_parts):
                    yield chunk
        self._response = response = model_response(
            self._native.get(), self._info, responses_api=self._responses_api
        )
        for call in response.message.tool_calls:
            yield ModelChunk(tool_call=call)
        yield ModelChunk(usage=response.usage, stop_reason=response.stop_reason)


def _start_chunks(
    event: PartStartEvent, previews: dict[int, _ToolPreview], text_parts: _TextParts
) -> Iterator[ModelChunk]:
    from pydantic_ai import messages as native

    # A start replaces whatever part previously used this index.
    previews.pop(event.index, None)
    part = event.part
    match part:
        case native.TextPart():
            ref = text_parts.reference(event.index, part.provider_details, start=True)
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
                preview.arguments = dict(args)
                arguments = json.dumps(preview.arguments, ensure_ascii=False)
                mode = ToolArgumentsMode.REPLACE
            yield ModelChunk(
                tool_call_delta=ToolCallDelta(
                    event.index, arguments, preview.name, preview.call_id, mode
                )
            )


def _delta_chunks(
    event: PartDeltaEvent, previews: dict[int, _ToolPreview], text_parts: _TextParts
) -> Iterator[ModelChunk]:
    from pydantic_ai import messages as native

    delta = event.delta
    match delta:
        case native.TextPartDelta():
            ref = text_parts.reference(event.index, delta.provider_details)
            yield ModelChunk(text=delta.content_delta, text_part=ref)
        case native.ThinkingPartDelta() if delta.content_delta:
            yield ModelChunk(reasoning=delta.content_delta)
        case native.ToolCallPartDelta():
            # Provider-executed native calls share this delta type but are
            # not previewed; the final response decides whether they are valid.
            preview = previews.get(event.index)
            if preview is None:
                return
            preview.name += delta.tool_name_delta or ""
            if delta.tool_call_id is not None:
                preview.call_id = delta.tool_call_id
            if isinstance(delta.args_delta, dict):
                # Each patch re-sends the full snapshot: payload grows with the
                # number of patches. Fine while providers send few of them.
                preview.arguments = {**(preview.arguments or {}), **delta.args_delta}
                arguments = json.dumps(preview.arguments, ensure_ascii=False)
                mode = ToolArgumentsMode.REPLACE
            else:
                arguments = delta.args_delta or ""
                mode = ToolArgumentsMode.APPEND
            yield ModelChunk(
                tool_call_delta=ToolCallDelta(
                    event.index, arguments, preview.name, preview.call_id, mode
                )
            )
