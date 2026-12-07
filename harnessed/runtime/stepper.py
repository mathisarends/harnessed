import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from uuid import uuid4

from harnessed.context import ContextStrategy, TokenCounter
from harnessed.context.budget import ContextBudget
from harnessed.errors import ConfigError, ContextLengthExceeded, OutputValidationError
from harnessed.events import (
    AssistantMessageEvent,
    InboxAddedEvent,
    InboxRemovalReason,
    InboxRemovedEvent,
    MessageAppendedEvent,
    ModelRequestedEvent,
    ModelRequestFailedEvent,
    ModelRequestOutcome,
    ModelUsageRecordedEvent,
    ObservationRecordedEvent,
    ObservationsIncludedEvent,
    OutputValidationFailedEvent,
    StepEndedEvent,
    StepOutcome,
    StepStartedEvent,
    SystemMessageEvent,
    ToolCallFinishedEvent,
    TurnEndedEvent,
    TurnOutcome,
    TurnStartedEvent,
    UserMessageEvent,
)
from harnessed.kernel import Scope
from harnessed.models import (
    AssistantMessage,
    GenerationSettings,
    Message,
    Model,
    ModelAttemptOutcome,
    ModelInfo,
    ModelRequest,
    ModelUsage,
    RetryKind,
    Role,
    StopReason,
    SystemMessage,
    ToolCall,
    ToolResult,
    UserMessage,
)
from harnessed.models.model import resolve_request_settings
from harnessed.output.handler import OutputHandler
from harnessed.prompts import SystemPromptStore
from harnessed.sessions.context import PendingObservations, SessionContext
from harnessed.sessions.log import SessionLog
from harnessed.tools import ToolRegistry

from .executor import ToolExecutor
from .hooks import (
    OutputDecision,
    PrepareOutput,
    PrepareRequest,
    PreStep,
    StepBudget,
    StepDecision,
)
from .options import StepSettings
from .respond import ModelResponder
from .retries import RequestRetries


@dataclass(frozen=True)
class _OpenStep:
    """The started step of a turn and the request prepared for it."""

    turn: str
    number: int
    budget: StepBudget | None
    model: Model | None
    request: ModelRequest


@dataclass
class _Answer:
    """The one reply an open step received and what remains to settle for it."""

    step: _OpenStep
    record: ModelRequestedEvent
    reply: AssistantMessage
    verdicts: dict[str, ToolResult]
    failure: str | None
    called: set[str] = field(default_factory=set)


class StepRunner:
    """Run the steps of one turn as operations on a single open step.

    A step is opened, answered once through ``respond`` or ``record``, has the
    reply's tool calls run and is closed. Each operation writes its own records.
    """

    def __init__(
        self,
        scope: Scope,
        log: SessionLog,
        options: StepSettings,
        outputs: OutputHandler,
        tools: ToolExecutor,
        responder: ModelResponder,
        context: SessionContext,
        observations: PendingObservations,
    ) -> None:
        self.scope = scope
        self.log = log
        self.options = options
        self.outputs = outputs
        self.tools = tools
        self._responder = responder
        self.context = context
        self.observations = observations
        self._retries = RequestRetries(log, options)
        self._open: _OpenStep | None = None
        self._answer: _Answer | None = None

    async def open(
        self, start: TurnStartedEvent, step: int, *, budget: StepBudget | None
    ) -> ModelRequest | None:
        """Admit pending input, start the step and prepare its request.

        Returns None when a ``PreStep`` hook rejected the input, which ends the turn.
        """
        if not await self._start_step(start.turn_id, step, budget=budget):
            return None
        model = self.scope.get(Model)
        request = await self._prepare_request(start.settings, model=model, step=step, budget=budget)
        self._open = _OpenStep(start.turn_id, step, budget, model, request)
        return request

    def pending_request(self) -> ModelRequest:
        """The request prepared for the open step, while it still awaits its reply."""
        return self._unanswered().request

    async def respond(
        self, request: ModelRequest, *, model: Model | None = None
    ) -> AssistantMessage | None:
        """Send the request to a model and record its reply.

        Returns None when the context strategy shortened the history after an
        overflow. The step is then closed and the next one retries.
        """
        opened = self._unanswered()
        if model is None:
            model = opened.model
        if model is None:
            raise ConfigError(
                "This step asks a model, and the session lists none: add a Model, "
                "or answer the step with record()"
            )
        request = await self._retained(opened, request)
        record = self._retries.request(request, uuid4().hex, model.info)
        answer = partial(
            self._responder.respond, record.request, model=model, request_id=record.request_id
        )
        try:
            reply = await self._request(record, answer)
        except ContextLengthExceeded as exceeded:
            await self._recover_context(
                record,
                request,
                exceeded,
                model=model,
                turn=opened.turn,
                step=opened.number,
                budget=opened.budget,
            )
            self._open = None
            return None
        except BaseException as error:
            await self._retries.finished(record, _failure_outcome(error))
            raise
        await self._accept(opened, record, reply)
        return reply

    async def record(
        self,
        request: ModelRequest,
        reply: AssistantMessage,
        *,
        model: ModelInfo,
        usage: ModelUsage | None,
    ) -> None:
        """Record a reply that something other than the session's model produced."""
        opened = self._unanswered()
        call_ids = {call.id for call in reply.tool_calls}
        if len(call_ids) != len(reply.tool_calls):
            raise ValueError("A reply cannot repeat a tool call id")
        request = await self._retained(opened, request)
        record = self._retries.request(request, uuid4().hex, model)
        if usage is None:
            usage = ModelUsage(0)
        answer = partial(self._append_reply, reply, usage, record.request_id)
        try:
            await self._request(record, answer)
        except BaseException as error:
            await self._retries.finished(record, _failure_outcome(error))
            raise
        await self._accept(opened, record, reply)

    async def call_tools(self, calls: Sequence[ToolCall]) -> tuple[ToolResult, ...]:
        """Run tool calls of the step's reply through policy, approvals and review."""
        answer = self._answered()
        planned = tuple(calls)
        for call in planned:
            if call not in answer.reply.tool_calls:
                raise ValueError(f"The reply of this step did not call {call.name!r}")
            if call.id in answer.called:
                raise ValueError(f"The call to {call.name!r} already ran in this step")
            answer.called.add(call.id)
        budget = answer.step.budget
        allow_execution = budget is None or not budget.is_final_step
        try:
            await self.tools.run(planned, results=answer.verdicts, allow_execution=allow_execution)
        except BaseException as error:
            await self._retries.finished(answer.record, _failure_outcome(error))
            raise
        events = self.log.current_turn().steps[-1].events
        finished = {
            event.call.id: event.result
            for event in events
            if isinstance(event, ToolCallFinishedEvent)
        }
        return tuple(finished[call.id] for call in planned)

    async def close(self) -> None:
        """End the answered step and settle its output correction."""
        answer = self._answered()
        pending = [call.name for call in answer.reply.tool_calls if call.id not in answer.called]
        if pending:
            names = ", ".join(pending)
            raise RuntimeError(f"Run the reply's tool calls before closing the step: {names}")
        opened = answer.step
        record = answer.record
        budget = opened.budget
        await self.log.append(StepEndedEvent(opened.turn, opened.number))
        self._open = None
        self._answer = None
        invalid = any(
            isinstance(event, OutputValidationFailedEvent) and event.message_id == answer.reply.id
            for event in self.log.current_turn().steps[-1].events
        )
        if invalid and answer.failure is None and self._may_correct_output(budget):
            if record.retry_kind == RetryKind.CONTEXT_RECOVERY:
                await self._retries.finished(record, ModelAttemptOutcome.SUCCEEDED)
            await self._retries.scheduled(record, RetryKind.OUTPUT_CORRECTION)
        else:
            await self._retries.finished(
                record,
                ModelAttemptOutcome.EXHAUSTED if invalid else ModelAttemptOutcome.SUCCEEDED,
                kind=RetryKind.OUTPUT_CORRECTION if invalid else None,
            )
        if answer.failure is not None:
            raise OutputValidationError(f"Structured output retry limit reached: {answer.failure}")

    def _unanswered(self) -> _OpenStep:
        opened = self._open
        if opened is None:
            raise RuntimeError("Open a step before answering it")
        if self._answer is not None:
            raise RuntimeError("A step takes one reply; close it and open the next step")
        return opened

    def _answered(self) -> _Answer:
        answer = self._answer
        if answer is None:
            raise RuntimeError("Answer the open step with respond() or record() first")
        return answer

    async def _retained(self, opened: _OpenStep, request: ModelRequest) -> ModelRequest:
        """Store inline images of a request the loop changed after it was prepared."""
        if request is opened.request:
            return request
        return await self.log.retain_request(request)

    async def _accept(
        self, opened: _OpenStep, record: ModelRequestedEvent, reply: AssistantMessage
    ) -> None:
        """Validate the reply against the request's output contract and keep the verdict."""
        try:
            verdicts, failure = await self.outputs.validate(reply, record.request.output_schema)
        except BaseException as error:
            await self._retries.finished(record, _failure_outcome(error))
            raise
        self._answer = _Answer(opened, record, reply, verdicts, failure)

    async def _append_reply(
        self, reply: AssistantMessage, usage: ModelUsage, request_id: str
    ) -> AssistantMessage:
        await self.log.append(ModelUsageRecordedEvent(usage, request_id=request_id))
        stop_reason = StopReason.TOOL_CALLS if reply.tool_calls else StopReason.END
        await self.log.append(
            AssistantMessageEvent(reply, request_id=request_id, stop_reason=stop_reason)
        )
        return reply

    async def _start_step(self, turn: str, step: int, *, budget: StepBudget | None) -> bool:
        """Apply PreStep to pending input and record the accepted step input."""
        pending = self.log.inbox.for_step(step)
        incoming = tuple(item.message for item in pending)
        decision = await self.scope.dispatch(
            PreStep(self.context, incoming, step, budget=budget),
            default=lambda incoming=incoming: StepDecision(incoming),
        )
        if not decision.accepted:
            for item in pending:
                await self.log.append(
                    InboxRemovedEvent(item.message.id, InboxRemovalReason.REJECTED)
                )
            await self.log.append(TurnEndedEvent(turn, TurnOutcome.REJECTED))
            return False
        await self.log.append(StepStartedEvent(turn, step))
        prompt = await self.scope[SystemPromptStore].render()
        previous_event = self.log.last(SystemMessageEvent)
        previous = previous_event.content if previous_event is not None else None
        if prompt != previous:
            await self.log.append(SystemMessageEvent(prompt))
        await self._record_input(pending, decision.messages)
        observations = self.observations.drain()
        for source, message, refs in observations:
            await self.log.append(ObservationRecordedEvent(message, source, turn, step, refs))
        return True

    async def _record_input(
        self, pending: tuple[InboxAddedEvent, ...], accepted: tuple[Message, ...]
    ) -> None:
        accepted_ids = {message.id for message in accepted}
        if len(accepted_ids) != len(accepted) or any(
            message.role not in (Role.USER, Role.SYSTEM) for message in accepted
        ):
            raise ValueError("PreStep must return unique user or system messages")
        for item in pending:
            if item.message.id not in accepted_ids:
                await self.log.append(InboxRemovedEvent(item.message.id))
        for message in accepted:
            event = (
                UserMessageEvent(message)
                if isinstance(message, UserMessage)
                else MessageAppendedEvent(message)
            )
            await self.log.append(event)

    async def _prepare_request(
        self,
        settings: GenerationSettings,
        *,
        model: Model | None,
        step: int,
        budget: StepBudget | None,
    ) -> ModelRequest:
        """Build the step's model request through hooks, output policy and compaction."""
        request = ModelRequest(
            self.log.messages,
            self.scope[ToolRegistry].visible_definitions(self.scope),
            settings=settings,
        )
        request = await self.scope.dispatch(
            PrepareRequest(self.context, request, step, budget=budget),
            default=lambda request=request: request,
        )
        final = budget is not None and budget.is_final_step
        if final:
            request = replace(
                request,
                tools=(),
                output_schema=None,
                messages=(*request.messages, SystemMessage(_FINAL_STEP_INSTRUCTION)),
            )
        elif model is not None:
            request = await self._prepare_output(request, model)
        if model is None:
            # Without a model there is no output mode, default or window to fit the request to.
            return await self.log.retain_request(request)
        return await self._fit_to_model(request, model, final=final)

    async def _fit_to_model(
        self, request: ModelRequest, model: Model, *, final: bool
    ) -> ModelRequest:
        """Resolve the model's defaults and let the context strategy shape the request."""
        request = resolve_request_settings(request, model.settings)
        request = await self.log.retain_request(request)
        strategy = self.scope.get(ContextStrategy)
        if strategy is not None:
            request = await strategy.prepare(request, model=model)
        if final:
            request = replace(request, tools=(), output_schema=None)
        if ContextBudget in self.scope:
            await self.scope[ContextBudget].check(
                request,
                context_window=model.info.context_window,
                counter=self.scope[TokenCounter],
            )
        return request

    async def _prepare_output(self, request: ModelRequest, model: Model) -> ModelRequest:
        schema = self.log.current_turn().start.output_schema
        output_decision = await self.scope.dispatch(
            PrepareOutput(self.context, request, schema),
            default=lambda: OutputDecision.ENFORCE,
        )
        if not isinstance(output_decision, OutputDecision):
            raise TypeError("PrepareOutput must return an OutputDecision")
        return self.outputs.prepare(
            request, schema, model=model, enforce=output_decision is OutputDecision.ENFORCE
        )

    async def _recover_context(
        self,
        record: ModelRequestedEvent,
        request: ModelRequest,
        exceeded: ContextLengthExceeded,
        *,
        model: Model,
        turn: str,
        step: int,
        budget: StepBudget | None,
    ) -> None:
        """Let the context strategy reduce history once and schedule a new step, or re-raise."""
        current = self.log.current_turn()
        strategy = self.scope.get(ContextStrategy)
        if (
            strategy is None
            or (budget is not None and budget.is_last_step)
            or any(item.reason == StepOutcome.CONTEXT_LIMIT for item in current.steps)
            or any(isinstance(event, AssistantMessageEvent) for event in current.steps[-1].events)
        ):
            await self._retries.finished(record, ModelAttemptOutcome.EXHAUSTED)
            raise exceeded
        try:
            recovered = await strategy.recover(request, model=model)
        except BaseException as error:
            await self._retries.finished(record, _failure_outcome(error))
            raise
        if not recovered:
            await self._retries.finished(record, ModelAttemptOutcome.EXHAUSTED)
            raise exceeded
        # A retry is a new model step. Completed tools and visible partial replies
        # are never replayed by retrying an in-progress step.
        await self.log.append(StepEndedEvent(turn, step, StepOutcome.CONTEXT_LIMIT))
        if record.retry_kind == RetryKind.OUTPUT_CORRECTION:
            await self._retries.finished(record, ModelAttemptOutcome.FAILED)
        await self._retries.scheduled(record, RetryKind.CONTEXT_RECOVERY)

    def _may_correct_output(self, budget: StepBudget | None) -> bool:
        """Whether another step and the token budget remain for an output correction."""
        turn = self.log.current_turn()
        limits = turn.start.limits
        if budget is not None and budget.step >= budget.last_tool_step:
            return False
        return (
            limits.token_budget is None
            or sum(
                event.usage.total_tokens
                for event in turn.events
                if isinstance(event, ModelUsageRecordedEvent)
            )
            < limits.token_budget
        )

    async def _request(
        self, record: ModelRequestedEvent, answer: Callable[[], Awaitable[AssistantMessage]]
    ) -> AssistantMessage:
        """Record the request, then its reply or the reason none was recorded."""
        request = record.request
        request_id = record.request_id
        try:
            included = self.log.included_observations(request)
            await self.log.append(record)
            await self.log.append(ObservationsIncludedEvent(request_id, included))
            await self._retries.started(record)
            return await answer()
        except BaseException as error:
            if self.log.request(request_id) is not None and not self.log.request_finished(
                request_id
            ):
                match error:
                    case asyncio.CancelledError():
                        outcome = ModelRequestOutcome.CANCELLED
                    case ContextLengthExceeded():
                        outcome = ModelRequestOutcome.CONTEXT_EXCEEDED
                    case _:
                        outcome = ModelRequestOutcome.FAILED
                await self.log.append(ModelRequestFailedEvent(request_id, outcome, str(error)))
            raise


_FINAL_STEP_INSTRUCTION = (
    "This is the final available step. End this turn with a text summary of the results, "
    "uncertainties and unfinished work based on the information already available. "
    "Do not call tools or claim unfinished work is complete."
)


def _failure_outcome(error: BaseException) -> ModelAttemptOutcome:
    if isinstance(error, asyncio.CancelledError):
        return ModelAttemptOutcome.CANCELLED
    return ModelAttemptOutcome.FAILED
