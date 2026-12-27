import asyncio
from dataclasses import replace
from uuid import uuid4

from pydantic import BaseModel

from harnessed.context import ContextBudget, ContextStrategy, TokenCounter
from harnessed.errors import (
    ContextLengthExceeded,
    DeclarationError,
    OutputValidationError,
    RecordError,
    SessionStateError,
)
from harnessed.events import (
    CompactionAppliedEvent,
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
    StepToolsSelectedEvent,
    TurnEndedEvent,
    TurnOutcome,
    UserMessageEvent,
)
from harnessed.hooks import (
    CallTools,
    DecideStep,
    OutputDecision,
    PrepareOutput,
    PrepareRequest,
    PreStep,
    StepAction,
    StepBudget,
    StepDecision,
    UseModel,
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
    ToolRequirementMode,
    UserMessage,
    resolve_request_settings,
)
from harnessed.output.contracts import FINAL_ANSWER, OutputTypes
from harnessed.output.handler import OutputHandler
from harnessed.sessions import TurnStart
from harnessed.sessions.checkpoint import RequestCheckpoint
from harnessed.sessions.context import PendingObservations, SessionContext
from harnessed.sessions.log import SessionLog
from harnessed.sessions.projections.turns import Step as RecordedStep
from harnessed.sessions.repair import InterruptedActivity
from harnessed.tools import ToolRegistry

from .executor import ToolExecutor
from .instructions import InstructionDelivery
from .options import StepSettings
from .requests import admit_request, opening_length, summary_policy, summary_request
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
        action = await self._decide(step, budget=budget)
        model = self.scope[Model]
        if isinstance(action, UseModel) and action.model is not None:
            model = action.model
        request = await self._assemble(start.settings, step, budget=budget)
        if isinstance(action, CallTools) and not self.log.budget.summary_due:
            tokens = self.context.token_budget
            if tokens is not None and tokens.spent >= tokens.limit:
                await self._end_budget(start.turn_id, step)
                return False
            message = self._local_message(action, request)
            await self.log.append(StepToolsSelectedEvent(message))
            await self._run_tools(start.turn_id, step, message)
            return True
        return await self._model_step(start.turn_id, step, request, model=model, budget=budget)

    async def _decide(self, step: int, *, budget: StepBudget | None) -> StepAction:
        if (budget is not None and budget.is_final_step) or self.log.budget.summary_due:
            return UseModel()
        action = await self.scope.dispatch(DecideStep(self.context, step, budget), default=UseModel)
        if not isinstance(action, UseModel | CallTools):
            raise DeclarationError("DecideStep must return UseModel or CallTools")
        return action

    def _local_message(self, action: CallTools, request: ModelRequest) -> AssistantMessage:
        requirement = request.tool_requirement
        visible = {tool.name for tool in request.tools}
        ids = {call.id for call in action.calls}
        for message in self.log.messages:
            if any(call.id in ids for call in message.tool_calls):
                raise DeclarationError("CallTools requires fresh call IDs")
        for call in action.calls:
            if call.name == FINAL_ANSWER or call.name not in visible:
                raise DeclarationError(f"CallTools selected unavailable tool {call.name!r}")
            if requirement.mode is ToolRequirementMode.NONE or requirement.name not in (
                None,
                call.name,
            ):
                raise DeclarationError(f"The tool requirement excludes {call.name!r}")
        return AssistantMessage(tool_calls=action.calls)

    async def _run_tools(
        self,
        turn: str,
        step: int,
        message: AssistantMessage,
        *,
        interrupted: InterruptedActivity | None = None,
    ) -> None:
        async with self.tools.streaming(enabled=False):
            await self.tools.run(message.tool_calls, interrupted=interrupted)
        await self.log.append(StepEndedEvent(turn, step))

    async def _model_step(
        self,
        turn: str,
        step: int,
        request: ModelRequest,
        *,
        model: Model,
        budget: StepBudget | None,
    ) -> bool:
        final_step = budget is not None and budget.is_final_step
        token_summary = not final_step and self.log.budget.summary_due
        prepared = await self._prepare_request(
            request, model=model, final=final_step or token_summary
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
            await self._end_budget(turn, step)
            return False
        request = admitted.request
        event = self._retries.request(request, uuid4().hex, model.info)
        record = RequestCheckpoint.of(event)
        async with self.tools.streaming(enabled=not (final_step or admitted.token_summary)):
            try:
                try:
                    response = await self._request(event, model)
                finally:
                    admitted.reservation.release()
            except ContextLengthExceeded as exceeded:
                await self.tools.discard()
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
            self.log.conclude_budget()
            await self.log.append(TurnEndedEvent(turn, TurnOutcome.TOKEN_BUDGET))
            return False
        return True

    async def _end_budget(self, turn: str, step: int) -> None:
        await self.log.append(StepEndedEvent(turn, step, StepOutcome.ABORTED))
        await self.log.append(TurnEndedEvent(turn, TurnOutcome.TOKEN_BUDGET))

    async def resume(
        self, start: TurnStart, step: RecordedStep, *, budget: StepBudget | None
    ) -> None:
        record = step.attempt
        answer = step.response
        if answer is None:
            raise SessionStateError("Resuming a step requires a recorded decision")
        if record is None:
            await self._run_tools(start.turn_id, step.number, answer, interrupted=self.log.activity)
            return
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

    async def _assemble(
        self, settings: GenerationSettings, step: int, *, budget: StepBudget | None
    ) -> ModelRequest:
        registry = self.scope[ToolRegistry]
        request = ModelRequest(
            self.log.messages, registry.visible_definitions(self.scope), settings=settings
        )
        return await self.scope.dispatch(
            PrepareRequest(self.context, request, step, budget=budget),
            default=lambda: request,
        )

    async def _prepare_request(
        self, request: ModelRequest, *, model: Model, final: bool
    ) -> ModelRequest:
        registry = self.scope[ToolRegistry]
        if final:
            request = summary_request(request, token_summary=self.log.budget.summary_due)
        else:
            request = await self._prepare_output(request, model)
        request = resolve_request_settings(request, model.settings)
        request = await self.log.retain_request(request)
        strategy = self.scope.get(ContextStrategy)
        if strategy is not None:
            request = await self._reduce_context(request, strategy, model=model)
            if final:
                request = summary_policy(request)
        request = registry.prepare_search(
            request, scope=self.scope, provides_hints=model.info.provides_tool_search_hints
        )
        if ContextBudget in self.scope:
            await self.scope[ContextBudget].check(
                request,
                context_window=model.info.context_window,
                counter=self.scope[TokenCounter],
            )
        stable = self.log.stable_messages(request.messages)
        if strategy is not None and not strategy.keeps_history:
            stable = min(stable, opening_length(request.messages))
        return replace(request, stable_messages=stable)

    async def _reduce_context(
        self, request: ModelRequest, strategy: ContextStrategy[BaseModel], *, model: Model
    ) -> ModelRequest:
        compaction = self.log.last(CompactionAppliedEvent)
        request = await strategy.prepare(request, model=model)
        if self.log.last(CompactionAppliedEvent) is compaction:
            return request
        updates = await self.scope[InstructionDelivery]()
        recorded = {message.id for message in self.log.messages}
        end = len(request.messages)
        while end and request.messages[end - 1].id not in recorded:
            end -= 1
        messages = (*request.messages[:end], *updates, *request.messages[end:])
        return replace(request, messages=messages)

    async def _prepare_output(self, request: ModelRequest, model: Model) -> ModelRequest:
        schema = self._output_schema(self.log.current_turn().start)
        output_decision = await self.scope.dispatch(
            PrepareOutput(self.context, request, schema),
            default=lambda: OutputDecision.ENFORCE,
        )
        if not isinstance(output_decision, OutputDecision):
            raise DeclarationError("PrepareOutput must return an OutputDecision")
        return self.outputs.prepare(
            request, schema, model=model, enforce=output_decision is OutputDecision.ENFORCE
        )

    def _output_schema(self, start: TurnStart) -> OutputSchema | None:
        if start.output_type is None:
            return None
        return self.scope[OutputTypes].schema(start.output_type)

    async def _start_step(self, start: TurnStart, step: int, *, budget: StepBudget | None) -> bool:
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
        await self.scope[InstructionDelivery]()
        await self._record_input(pending, decision.messages)
        observations = self.observations.drain()
        for source, message, refs in observations:
            await self.log.append(ObservationRecordedEvent(message, source, turn, step, refs))
        return True

    def _step_input(self, start: TurnStart, step: int) -> tuple[InboxAddedEvent, ...]:
        inbox = self.log.inbox
        earlier = self.log.current_turn().steps
        unrecorded = all(item.unanswered for item in earlier) and any(
            item.message.id == start.input_id for item in inbox.next_turn
        )
        return inbox.for_step(1 if unrecorded else step)

    async def _record_input(
        self, pending: tuple[InboxAddedEvent, ...], accepted: tuple[Message, ...]
    ) -> None:
        accepted_ids = {message.id for message in accepted}
        if len(accepted_ids) != len(accepted) or any(
            message.type not in (Role.USER, Role.SYSTEM) for message in accepted
        ):
            raise RecordError("PreStep must return unique user or system messages")
        for message in accepted:
            event = (
                UserMessageEvent(message)
                if isinstance(message, UserMessage)
                else MessageAppendedEvent(message)
            )
            await self.log.append(event)
        for item in pending:
            if item.message.id not in accepted_ids:
                await self.log.append(InboxRemovedEvent(item.message.id))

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
        current = self.log.current_turn()
        strategy = None if last else self.scope.get(ContextStrategy)
        if (
            strategy is None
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
            return await self._responder(
                request, model=model, request_id=request_id, on_call=self.tools.offer
            )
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
