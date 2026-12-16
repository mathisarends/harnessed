from dataclasses import replace

from harnessed.errors import ConfigError, SessionStateError
from harnessed.events import Message, MessageLifetime, Output
from harnessed.kernel import Scope
from harnessed.models import (
    AssistantMessage,
    Model,
    ModelRequest,
    OutputMode,
    OutputSchema,
    StopReason,
    TokenLimitBehavior,
    ToolDefinition,
    ToolResult,
    UserMessage,
)
from harnessed.sessions.log import SessionLog

from .contracts import FINAL_ANSWER, OutputTypes, OutputValues, validation_note


class OutputHandler:
    """Prepare and validate one turn's structured output under the loop's step settings."""

    def __init__(
        self,
        scope: Scope,
        log: SessionLog,
        values: OutputValues,
        *,
        output_retries: int,
        on_max_tokens: TokenLimitBehavior,
    ) -> None:
        self.scope = scope
        self.log = log
        self.values = values
        self.output_retries = output_retries
        self.on_max_tokens = on_max_tokens

    def prepare(
        self,
        request: ModelRequest,
        schema: OutputSchema | None,
        *,
        model: Model,
        enforce: bool = True,
    ) -> ModelRequest:
        """Expose either native JSON output or one reserved, side-effect-free answer tool."""
        if schema is None:
            return request
        # A reopened turn asks for the output type as it is now, not as it was stored.
        current = self.scope[OutputTypes].resolve(schema).definition
        if any(tool.name == FINAL_ANSWER for tool in request.tools):
            raise ConfigError("The tool name 'final_answer' is reserved for structured output")
        if not enforce:
            return replace(request, output_schema=None)
        mode = OutputMode.NATIVE if model.info.supports_structured_output else OutputMode.TOOL
        schema = replace(current, mode=mode)
        tools = request.tools
        if mode == OutputMode.TOOL:
            tools = (
                *tools,
                ToolDefinition(
                    FINAL_ANSWER,
                    "Return the final answer after completing any other tools.",
                    schema.json_schema,
                ),
            )
        return replace(request, tools=tools, output_schema=schema)

    async def validate(
        self, response: AssistantMessage, schema: OutputSchema | None
    ) -> tuple[dict[str, ToolResult], str | None]:
        """Commit the verdict before control-call pairs; return a bounded terminal failure."""
        if schema is None:
            return {}, None
        current = self.log.current_turn()
        outputs = [call for call in response.tool_calls if call.name == FINAL_ANSWER]
        ordinary = [call for call in response.tool_calls if call.name != FINAL_ANSWER]
        if not outputs and ordinary:
            return {}, None
        answer = self.log.last(Message.AssistantEvent)
        if answer is None:
            raise SessionStateError("Output validation requires a recorded assistant message")
        if not outputs and (
            answer.stop_reason in (StopReason.CONTENT_FILTER, StopReason.ERROR)
            or (
                answer.stop_reason == StopReason.MAX_TOKENS
                and self.on_max_tokens != TokenLimitBehavior.CONTINUE
            )
        ):
            return {}, None
        compiled = self.scope[OutputTypes].resolve(schema)
        try:
            if ordinary or len(outputs) > 1:
                raise ValueError("Finish application tools before returning one final answer")
            if outputs and outputs[0].malformed is not None:
                raise ValueError("Tool arguments must be a valid JSON object")
            if schema.mode == OutputMode.TOOL and not outputs:
                raise ValueError("Use final_answer to return the declared response")
            value, data = compiled.parse(
                dict(outputs[0].arguments) if outputs else response.answer_text
            )
        except Exception as error:
            # Feed arbitrary application-validator failures into output correction.
            note = str(error) if ordinary or len(outputs) > 1 else validation_note(error)
            failures = {
                e.message_id for e in current.events if isinstance(e, Output.ValidationFailedEvent)
            }
            attempt = len(failures) + 1
            for call in outputs or [None]:
                await self.log.append(
                    Output.ValidationFailedEvent(
                        current.id,
                        schema.id,
                        response.id,
                        attempt,
                        note,
                        call.id if call is not None else None,
                    )
                )
            if not outputs:
                await self.log.append(
                    Message.AppendedEvent(UserMessage(note), MessageLifetime.TURN, current.id)
                )
            return (
                {call.id: ToolResult.error(note) for call in outputs},
                note if attempt > self.output_retries else None,
            )
        proof = Output.ValidatedEvent(
            current.id, schema.id, response.id, data, outputs[0].id if outputs else None
        )
        try:
            await self.log.append(proof)
        finally:
            # Persistence acknowledges before listener delivery, even if the caller is cancelled.
            if self.log.last(Output.ValidatedEvent) is proof:
                self.values.put(proof.id, schema.id, value)
        return {call.id: ToolResult(_ACCEPTED) for call in outputs}, None

    def recorded(
        self, response: AssistantMessage
    ) -> tuple[dict[str, ToolResult], str | None] | None:
        """Return the verdict committed before the session closed, so it counts only once."""
        verdicts = [
            event
            for event in self.log.current_turn().steps[-1].events
            if isinstance(event, Output.ValidatedEvent | Output.ValidationFailedEvent)
            and event.message_id == response.id
        ]
        if not verdicts:
            return None
        results: dict[str, ToolResult] = {}
        failure = None
        for verdict in verdicts:
            result = ToolResult(_ACCEPTED)
            if isinstance(verdict, Output.ValidationFailedEvent):
                result = ToolResult.error(verdict.message)
                if verdict.attempt > self.output_retries:
                    failure = verdict.message
            if verdict.call_id is not None:
                results[verdict.call_id] = result
        return results, failure


_ACCEPTED = "Structured answer accepted."
