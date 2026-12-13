from dataclasses import replace
from uuid import uuid4

from harnessed.events import Message, Reasoning, Text, Tool
from harnessed.events import Model as ModelEvents
from harnessed.hooks import PriceUsage, StreamModel
from harnessed.kernel import Scope
from harnessed.models import (
    AssistantMessage,
    Model,
    ModelAttemptOutcome,
    ModelChunk,
    ModelRequest,
    ModelResponse,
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
from .exchange import Exchange


class ModelResponder:
    def __init__(self, scope: Scope, log: SessionLog, context: SessionContext) -> None:
        self.scope = scope
        self.log = log
        self.context = context

    async def respond(
        self, request: ModelRequest, *, model: Model | Exchange, request_id: str
    ) -> AssistantMessage:
        with span(
            "harnessed.model",
            scope=self.scope,
            session_id=self.log.id,
            model=model.info.name,
            request_id=request_id,
        ) as current:
            diagnostics = RequestDiagnostics(self.log, request_id)
            try:
                with model_diagnostics(diagnostics.receive):
                    transport = await self.log.resolve_request(request)
                    current.set_attribute("request", transport)
                    message_id = uuid4().hex
                    if isinstance(model, Exchange):
                        response = await model.respond(transport)
                        await self._publish_answer(message_id, response.message)
                    else:
                        response = await self._stream_response(
                            transport,
                            model=model,
                            request_id=request_id,
                            message_id=message_id,
                            trace=current,
                            diagnostics=diagnostics,
                        )
                    answer = await self._commit(
                        response, model, message_id=message_id, request_id=request_id, trace=current
                    )
                await diagnostics.finish(ModelAttemptOutcome.SUCCEEDED)
                return answer
            except BaseException as error:
                await diagnostics.failed(error)
                raise
            finally:
                diagnostics.closed = True

    async def _stream_response(
        self,
        transport: ModelRequest,
        *,
        message_id: str,
        model: Model,
        request_id: str,
        trace: Span,
        diagnostics: RequestDiagnostics,
    ) -> ModelResponse:
        calls: list[ToolCall] = []
        text = AssistantTextBuffer()
        reasoning: list[str] = []
        stream: ModelStream | None = None

        try:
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
                    if chunk.tool_call is not None:
                        calls.append(chunk.tool_call)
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
                    Message.AssistantEvent(partial, request_id=request_id, interrupted=True)
                )
            raise

        call_ids = {call.id for call in calls}
        if len(call_ids) != len(calls):
            raise ValueError("The model returned duplicate tool call ids")
        return response

    async def _publish_answer(self, message_id: str, message: AssistantMessage) -> None:
        if message.reasoning:
            await self.log.publish(Reasoning.DeltaEvent(message_id, message.reasoning))
        if isinstance(message.content, str):
            if message.content:
                await self.log.publish(Text.DeltaEvent(message_id, message.content))
        else:
            for part in message.content:
                await self.log.publish(Text.DeltaEvent(message_id, part.text, text_part=part.ref))

    async def _commit(
        self,
        response: ModelResponse,
        model: Model | Exchange,
        *,
        message_id: str,
        request_id: str,
        trace: Span,
    ) -> AssistantMessage:
        trace.set_attribute("output", response.message)
        trace.set_attribute("stop_reason", response.stop_reason)
        calls = response.message.tool_calls
        call_ids = {call.id for call in calls}
        if len(call_ids) != len(calls):
            raise ValueError("The model returned duplicate tool call ids")
        usage = await self._record_usage(response.usage, model=model, request_id=request_id)
        trace.set_attribute("usage", usage)
        final = replace(response.message, id=message_id)
        await self.log.append(
            Message.AssistantEvent(final, request_id=request_id, stop_reason=response.stop_reason)
        )
        return final

    async def _record_usage(
        self, usage: ModelUsage, *, model: Model | Exchange, request_id: str
    ) -> ModelUsage:
        """Price the usage through PriceUsage hooks and record it with its model."""
        priced = await self.scope.dispatch(PriceUsage(usage, model.info), default=lambda: usage)
        self.log.budget.record(priced.total_tokens)
        await self.log.append(
            ModelEvents.UsageRecordedEvent(priced, request_id=request_id, model=model.info)
        )
        return priced

    async def _publish_deltas(self, message_id: str, chunk: ModelChunk) -> None:
        """Publish a chunk's transient text, reasoning and tool-call generation deltas."""
        if chunk.text or chunk.text_part is not None:
            await self.log.publish(
                Text.DeltaEvent(message_id, chunk.text, text_part=chunk.text_part)
            )
        if chunk.reasoning:
            await self.log.publish(Reasoning.DeltaEvent(message_id, chunk.reasoning))
        if chunk.tool_call_start is not None:
            await self.log.publish(
                Tool.CallGenerationStartedEvent(message_id, chunk.tool_call_start)
            )
        if chunk.tool_call_delta is not None:
            await self.log.publish(Tool.ArgumentsDeltaEvent(message_id, chunk.tool_call_delta))
