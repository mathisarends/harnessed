import asyncio
from dataclasses import replace
from uuid import uuid4

from harnessed.context import ContextStrategy, TokenCounter
from harnessed.context.budget import ContextBudget
from harnessed.errors import ContextLengthExceeded, OutputValidationError, SessionStateError
from harnessed.events import (
    InboxAddedEvent,
    InboxRemovalReason,
    InboxRemovedEvent,
    MessageAppendedEvent,
    ModelRequestedEvent,
    ModelRequestFailedEvent,
    ModelRequestOutcome,
    ObservationRecordedEvent,
    ObservationsIncludedEvent,
    StepEndedEvent,
    StepOutcome,
    StepStartedEvent,
    SystemMessageEvent,
    TurnEndedEvent,
    TurnOutcome,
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
    OutputSchema,
    RetryKind,
    Role,
    UserMessage,
)
from harnessed.models.model import resolve_request_settings
from harnessed.output.contracts import OutputTypes
from harnessed.output.handler import OutputHandler
from harnessed.prompts import SystemPromptStore
from harnessed.sessions import TurnStart
from harnessed.sessions.checkpoint import RequestCheckpoint
from harnessed.sessions.context import PendingObservations, SessionContext
from harnessed.sessions.log import SessionLog
from harnessed.sessions.projections.turns import Step as RecordedStep
from harnessed.sessions.repair import InterruptedActivity
from harnessed.tools import ToolRegistry

from .executor import ToolExecutor
from .options import StepSettings
from .requests import admit_request, summary_policy, summary_request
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

    async def run(self, start: TurnStart, step: int, *, budget: StepBudget | None) -> bool:
        if not await self._start_step(start, step, budget=budget):
            return False
        turn = start.turn_id
        model = self.scope[Model]
        final_step = budget is not None and budget.is_final_step
        token_summary = not final_step and self.log.budget.summary_due
        prepared = await self._prepare_request(
            start.settings, model=model, step=step, budget=budget, final=final_step or token_summary
        )
        admitted = await admit_request(
            prepared,
            model.info,
            self.log.budget,
            scope=self.scope,
            final_step=final_step,
            token_summary=token_summary,
        )
        if admitted is None:
            await self.log.append(StepEndedEvent(turn, step, StepOutcome.ABORTED))
            await self.log.append(TurnEndedEvent(turn, TurnOutcome.TOKEN_BUDGET))
            return False
        request = admitted.request
        event = self._retries.request(request, uuid4().hex, model.info)
        record = RequestCheckpoint.of(event)
        try:
            try:
                response = await self._request(event, model)
            finally:
                admitted.reservation.release()
        except ContextLengthExceeded as exceeded:
            await self._recover_context(
                record,
                request,
                exceeded,
                model=model,
                turn=turn,
                step=step,
                last=admitted.token_summary or (budget is not None and budget.is_last_step),
            )
            return True
        except BaseException as error:
            await self._retries.finished(record, _failure_outcome(error))
            raise
        await self._finish_step(
            record,
            response,
            request.output_schema,
            turn=turn,
            step=step,
            budget=budget,
            final=final_step or admitted.token_summary,
        )
        if admitted.token_summary:
            self.log.budget.conclude()
            await self.log.append(TurnEndedEvent(turn, TurnOutcome.TOKEN_BUDGET))
            return False
        return True

    async def resume(
        self, start: TurnStart, step: RecordedStep, *, budget: StepBudget | None
    ) -> None:
        """Finish a step whose model answer was recorded before the session closed."""
        record = step.attempt
        answer = step.response
        if record is None or answer is None:
            raise SessionStateError("Resuming a step requires its request and reply")
        schema = self._output_schema(start)
        if schema is None or record.output_mode is None:
            schema = None
        else:
            schema = replace(schema, mode=record.output_mode)
        await self._finish_step(
            record,
            answer,
            schema,
            turn=start.turn_id,
            step=step.number,
            budget=budget,
            final=record.final,
            interrupted=self.log.activity,
        )

    def _output_schema(self, start: TurnStart) -> OutputSchema | None:
        """The schema of the turn's output type as the application registers it now."""
        if start.output_type is None:
            return None
        return self.scope[OutputTypes].schema(start.output_type)

    def _step_input(self, start: TurnStart, step: int) -> tuple[InboxAddedEvent, ...]:
        """The queued input of a step, including turn input an interrupted step never recorded."""
        inbox = self.log.inbox
        earlier = self.log.current_turn().steps
        unrecorded = all(item.unanswered for item in earlier) and any(
            item.message.id == start.input_id for item in inbox.next_turn
        )
        return inbox.for_step(1 if unrecorded else step)

    async def _start_step(self, start: TurnStart, step: int, *, budget: StepBudget | None) -> bool:
        """Apply PreStep to pending input and record the accepted step input."""
        turn = start.turn_id
        pending = self._step_input(start, step)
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
        for message in accepted:
            event = (
                UserMessageEvent(message)
                if isinstance(message, UserMessage)
                else MessageAppendedEvent(message)
            )
            await self.log.append(event)
        # A removal is committed at once, so its replacement must already be recorded.
        for item in pending:
            if item.message.id not in accepted_ids:
                await self.log.append(InboxRemovedEvent(item.message.id))

    async def _prepare_request(
        self,
        settings: GenerationSettings,
        *,
        model: Model,
        step: int,
        budget: StepBudget | None,
        final: bool,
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
        if final:
            request = summary_request(request, token_summary=self.log.budget.summary_due)
        else:
            request = await self._prepare_output(request, model)
        request = resolve_request_settings(request, model.settings)
        request = await self.log.retain_request(request)
        strategy = self.scope.get(ContextStrategy)
        if strategy is not None:
            request = await strategy.prepare(request, model=model)
            if final:
                # Context strategies can change the request after the summary instruction.
                request = summary_policy(request)
        if ContextBudget in self.scope:
            await self.scope[ContextBudget].check(
                request,
                context_window=model.info.context_window,
                counter=self.scope[TokenCounter],
            )
        return request

    async def _prepare_output(self, request: ModelRequest, model: Model) -> ModelRequest:
        schema = self._output_schema(self.log.current_turn().start)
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
        record: RequestCheckpoint,
        request: ModelRequest,
        exceeded: ContextLengthExceeded,
        *,
        model: Model,
        turn: str,
        step: int,
        last: bool,
    ) -> None:
        """Let the context strategy reduce history once and schedule a new step, or re-raise."""
        current = self.log.current_turn()
        strategy = self.scope.get(ContextStrategy)
        if (
            strategy is None
            or last
            or any(item.reason == StepOutcome.CONTEXT_LIMIT for item in current.steps)
            or current.steps[-1].response is not None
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
        record: RequestCheckpoint,
        response: AssistantMessage,
        schema: OutputSchema | None,
        *,
        turn: str,
        step: int,
        budget: StepBudget | None,
        final: bool,
        interrupted: InterruptedActivity | None = None,
    ) -> None:
        """Validate output, run tools, close the step and settle output corrections."""
        try:
            verdict = self.outputs.recorded(response) if interrupted is not None else None
            if verdict is None:
                verdict = await self.outputs.validate(response, schema)
            results, failure = verdict
            await self.tools.run(
                response.tool_calls,
                results=results,
                allow_execution=not final,
                interrupted=interrupted,
            )
        except BaseException as error:
            await self._retries.finished(record, _failure_outcome(error))
            raise
        await self.log.append(StepEndedEvent(turn, step))
        invalid = bool(self.log.current_turn().steps[-1].rejected)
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
        if budget is not None and budget.step >= budget.last_tool_step:
            return False
        tokens = self.context.token_budget
        return tokens is None or (tokens.spent < tokens.limit and not self.log.budget.summary_due)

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


def _failure_outcome(error: BaseException) -> ModelAttemptOutcome:
    if isinstance(error, asyncio.CancelledError):
        return ModelAttemptOutcome.CANCELLED
    return ModelAttemptOutcome.FAILED
