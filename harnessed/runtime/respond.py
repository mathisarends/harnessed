from collections.abc import Callable
from dataclasses import replace
from uuid import uuid4

from harnessed.errors import RecordError
from harnessed.events import (
    AssistantMessageEvent,
    ModelRequestedEvent,
    ModelUsageRecordedEvent,
    ReasoningDeltaEvent,
    TextDeltaEvent,
    ToolArgumentsDeltaEvent,
    ToolCallGenerationStartedEvent,
)
from harnessed.hooks import PriceUsage, StreamModel
from harnessed.kernel import Scope
from harnessed.models import (
    AssistantMessage,
    Model,
    ModelAttemptOutcome,
    ModelChunk,
    ModelRequest,
    ModelStream,
    ModelUsage,
    ToolCall,
    model_diagnostics,
)
from harnessed.models.assistant_text import AssistantTextBuffer
from harnessed.sessions import SessionContext
from harnessed.sessions.log import SessionLog
from harnessed.tracing import Span, span

from .diagnostics import RequestDiagnostics


class ModelResponder:
    def __init__(self, scope: Scope, log: SessionLog, context: SessionContext) -> None:
        self.scope = scope
        self.log = log
        self.context = context

    async def __call__(
        self,
        request: ModelRequest,
        *,
        model: Model,
        request_id: str,
        on_call: Callable[[ToolCall], None],
    ) -> AssistantMessage:
        with span(
            "harnessed.model",
            scope=self.scope,
            session_id=self.log.id,
            model=model.info.name,
            request_id=request_id,
        ) as current:
            requested = self.log.last(ModelRequestedEvent)
            if requested is not None and requested.prefix_change is not None:
                current.set_attribute("prefix_change", requested.prefix_change.value)
            diagnostics = RequestDiagnostics(self.log, request_id)
            try:
                with model_diagnostics(diagnostics.receive):
                    response = await self._stream_response(
                        request,
                        model=model,
                        request_id=request_id,
                        trace=current,
                        on_call=on_call,
                        diagnostics=diagnostics,
                    )
                await diagnostics.finish(ModelAttemptOutcome.SUCCEEDED)
                return response
            except BaseException as error:
                await diagnostics.failed(error)
                raise
            finally:
                diagnostics.closed = True

    async def _stream_response(
        self,
        request: ModelRequest,
        *,
        model: Model,
        request_id: str,
        trace: Span,
        on_call: Callable[[ToolCall], None],
        diagnostics: RequestDiagnostics,
    ) -> AssistantMessage:
        message_id = uuid4().hex
        calls: list[ToolCall] = []
        text = AssistantTextBuffer()
        reasoning: list[str] = []
        stream: ModelStream | None = None

        try:
            transport = await self.log.resolve_request(request)
            trace.set_attribute("request", transport)
            manager = await self.scope.dispatch(
                StreamModel(self.context, transport, model, request_id=request_id),
                default=lambda: model.stream(transport),
            )
            async with manager as stream:
                async for chunk in stream:
                    if chunk.diagnostic is not None:
                        await diagnostics.receive(chunk.diagnostic)
                    if (
                        chunk.text
                        or chunk.reasoning
                        or chunk.tool_call
                        or chunk.tool_call_start
                        or chunk.tool_call_delta
                    ):
                        diagnostics.partial = True
                    text.append(chunk.text, chunk.text_part)
                    if chunk.reasoning:
                        reasoning.append(chunk.reasoning)
                    if chunk.tool_call_candidate is not None:
                        on_call(chunk.tool_call_candidate)
                    if chunk.tool_call is not None:
                        calls.append(chunk.tool_call)
                        on_call(chunk.tool_call)
                    await self._publish_deltas(message_id, chunk)
                response = stream.response()
        except BaseException:
            if stream is not None and (usage := stream.usage) is not None:
                usage = await self._record_usage(usage, model=model, request_id=request_id)
                trace.set_attribute("usage", usage)
            partial_content = text.content()
            if partial_content or reasoning:
                partial = AssistantMessage(
                    partial_content, tuple(calls), reasoning="".join(reasoning), id=message_id
                )
                trace.set_attribute("output", partial)
                await self.log.append(
                    AssistantMessageEvent(partial, request_id=request_id, interrupted=True)
                )
            raise
        trace.set_attribute("output", response.message)
        trace.set_attribute("stop_reason", response.stop_reason)
        call_ids = {call.id for call in calls}
        if len(call_ids) != len(calls):
            raise RecordError("The model returned duplicate tool call ids")
        usage = await self._record_usage(response.usage, model=model, request_id=request_id)
        trace.set_attribute("usage", usage)
        final = replace(response.message, id=message_id)
        await self.log.append(
            AssistantMessageEvent(final, request_id=request_id, stop_reason=response.stop_reason)
        )
        return final

    async def _record_usage(
        self, usage: ModelUsage, *, model: Model, request_id: str
    ) -> ModelUsage:
        priced = await self.scope.dispatch(PriceUsage(usage, model.info), default=lambda: usage)
        self.log.spend_tokens(priced.total_tokens)
        await self.log.append(
            ModelUsageRecordedEvent(priced, request_id=request_id, model=model.info)
        )
        return priced

    async def _publish_deltas(self, message_id: str, chunk: ModelChunk) -> None:
        if chunk.text or chunk.text_part is not None:
            await self.log.publish(
                TextDeltaEvent(message_id, chunk.text, text_part=chunk.text_part)
            )
        if chunk.reasoning:
            await self.log.publish(ReasoningDeltaEvent(message_id, chunk.reasoning))
        if chunk.tool_call_start is not None:
            await self.log.publish(
                ToolCallGenerationStartedEvent(message_id, chunk.tool_call_start)
            )
        if chunk.tool_call_delta is not None:
            await self.log.publish(ToolArgumentsDeltaEvent(message_id, chunk.tool_call_delta))
