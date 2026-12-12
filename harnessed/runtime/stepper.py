import asyncio
from dataclasses import replace
from uuid import uuid4

from harnessed.context import ContextStrategy, TokenCounter
from harnessed.context.budget import ContextBudget
from harnessed.errors import ContextLengthExceeded, OutputValidationError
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
    TurnEndedEvent,
    TurnOutcome,
    TurnStartedEvent,
    UserMessageEvent,
)
from harnessed.hooks import (
    OutputDecision,
    PrepareOutput,
    PrepareRequest,
    PreStep,
    StepBudget,
    StepDecision,
)
from harnessed.kernel import Scope
from harnessed.models import (
    AssistantMessage,
    GenerationSettings,
    Message,
    Model,
    ModelAttemptOutcome,
    ModelRequest,
    RetryKind,
    Role,
    SystemMessage,
    ToolRequirement,
    UserMessage,
)
from harnessed.models.model import resolve_request_settings
from harnessed.output.handler import OutputHandler
from harnessed.prompts import SystemPromptStore
from harnessed.sessions.context import PendingObservations, SessionContext
from harnessed.sessions.log import SessionLog
from harnessed.tools import ToolRegistry

from .executor import ToolExecutor
from .options import StepSettings
from .respond import ModelResponder
from .retries import RequestRetries


class StepRunner:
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

    async def run(self, start: TurnStartedEvent, step: int, *, budget: StepBudget | None) -> bool:
        if not await self._start_step(start.turn_id, step, budget=budget):
            return False
        turn = start.turn_id
        model = self.scope[Model]
        request = await self._prepare_request(start.settings, model=model, step=step, budget=budget)
        request_id = uuid4().hex
        record = self._retries.request(request, request_id, model.info)
        try:
            response = await self._request(record, model)
        except ContextLengthExceeded as exceeded:
            await self._recover_context(
                record, request, exceeded, model=model, turn=turn, step=step, budget=budget
            )
            return True
        except BaseException as error:
            await self._retries.finished(record, _failure_outcome(error))
            raise
        await self._finish_step(record, response, request, turn=turn, step=step, budget=budget)
        return True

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
        self, settings: GenerationSettings, *, model: Model, step: int, budget: StepBudget | None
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
                tool_requirement=ToolRequirement.auto(),
                messages=(*request.messages, SystemMessage(_FINAL_STEP_INSTRUCTION)),
            )
        else:
            request = await self._prepare_output(request, model)
        request = resolve_request_settings(request, model.settings)
        request = await self.log.retain_request(request)
        strategy = self.scope.get(ContextStrategy)
        if strategy is not None:
            request = await strategy.prepare(request, model=model)
        if final:
            request = replace(
                request, tools=(), output_schema=None, tool_requirement=ToolRequirement.auto()
            )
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

    async def _finish_step(
        self,
        record: ModelRequestedEvent,
        response: AssistantMessage,
        request: ModelRequest,
        *,
        turn: str,
        step: int,
        budget: StepBudget | None,
    ) -> None:
        """Validate output, run tools, close the step and settle output corrections."""
        try:
            results, failure = await self.outputs.validate(response, request.output_schema)
            allow_execution = budget is None or not budget.is_final_step
            await self.tools.run(
                response.tool_calls, results=results, allow_execution=allow_execution
            )
        except BaseException as error:
            await self._retries.finished(record, _failure_outcome(error))
            raise
        await self.log.append(StepEndedEvent(turn, step))
        invalid = any(
            isinstance(event, OutputValidationFailedEvent) and event.message_id == response.id
            for event in self.log.current_turn().steps[-1].events
        )
        if invalid and failure is None and self._may_correct_output(budget):
            if record.retry_kind == RetryKind.CONTEXT_RECOVERY:
                await self._retries.finished(record, ModelAttemptOutcome.SUCCEEDED)
            await self._retries.scheduled(record, RetryKind.OUTPUT_CORRECTION)
        else:
            await self._retries.finished(
                record,
                ModelAttemptOutcome.EXHAUSTED if invalid else ModelAttemptOutcome.SUCCEEDED,
                kind=RetryKind.OUTPUT_CORRECTION if invalid else None,
            )
        if failure is not None:
            raise OutputValidationError(f"Structured output retry limit reached: {failure}")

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

    async def _request(self, record: ModelRequestedEvent, model: Model) -> AssistantMessage:
        request = record.request
        request_id = record.request_id
        try:
            included = self.log.included_observations(request)
            await self.log.append(record)
            await self.log.append(ObservationsIncludedEvent(request_id, included))
            await self._retries.started(record)
            return await self._responder.respond(request, model=model, request_id=request_id)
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
