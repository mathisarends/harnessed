import asyncio
from uuid import uuid4

from harnessed.context import ContextStrategy, TokenCounter
from harnessed.context.budget import ContextBudget
from harnessed.errors import ConfigError, ContextLengthExceeded, OutputValidationError
from harnessed.events import (
    Inbox,
    InboxRemovalReason,
    ModelRequestOutcome,
    Observation,
    Output,
    Step,
    StepOutcome,
    Turn,
    TurnOutcome,
)
from harnessed.events import Message as MessageEvents
from harnessed.events import Model as ModelEvents
from harnessed.hooks import (
    OutputDecision,
    PrepareOutput,
    PrepareRequest,
    PreStep,
    ResolveDelegation,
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
    ModelInfo,
    ModelRequest,
    RetryKind,
    Role,
    ToolCall,
    ToolRequirementMode,
    UserMessage,
)
from harnessed.models.model import resolve_request_settings
from harnessed.output.handler import OutputHandler
from harnessed.prompts import SystemPromptStore
from harnessed.sessions.context import PendingObservations, SessionContext
from harnessed.sessions.log import SessionLog
from harnessed.tools import ToolRegistry

from .exchange import Exchange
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

    async def run(
        self,
        start: Turn.StartedEvent,
        step: int,
        *,
        budget: StepBudget | None,
        exchange: Exchange | ToolCall | ResolveDelegation | None,
    ) -> bool:
        if not await self._start_step(start.turn_id, step, budget=budget):
            return False
        final_step = budget is not None and budget.is_final_step
        if isinstance(exchange, ToolCall | ResolveDelegation):
            return await self._action(start, step, exchange, budget=budget, final=final_step)
        model = self.scope[Model] if exchange is None else exchange
        return await self._model_step(
            start, step, model=model, budget=budget, final_step=final_step
        )

    async def _model_step(
        self,
        start: Turn.StartedEvent,
        step: int,
        *,
        model: Model | Exchange,
        budget: StepBudget | None,
        final_step: bool,
    ) -> bool:
        """Request one response and run its tools. Return False when the step ends the turn."""
        turn = start.turn_id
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
            await self._end_before_request(turn, step, TurnOutcome.TOKEN_BUDGET)
            return False
        request = admitted.request
        record = self._retries.request(request, uuid4().hex, model.info)
        try:
            try:
                response = await self._request(record, model)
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
            request,
            turn=turn,
            step=step,
            budget=budget,
            final=final_step or admitted.token_summary,
        )
        if admitted.token_summary:
            self.log.budget.conclude()
            await self.log.append(Turn.EndedEvent(turn, TurnOutcome.TOKEN_BUDGET))
            return False
        return True

    async def _end_before_request(self, turn: str, step: int, outcome: TurnOutcome) -> None:
        """End a started step and its turn when a limit leaves no request to send."""
        await self.log.append(Step.EndedEvent(turn, step, StepOutcome.ABORTED))
        await self.log.append(Turn.EndedEvent(turn, outcome))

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
                    Inbox.RemovedEvent(item.message.id, InboxRemovalReason.REJECTED)
                )
            await self.log.append(Turn.EndedEvent(turn, TurnOutcome.REJECTED))
            return False
        await self.log.append(Step.StartedEvent(turn, step))
        prompt = await self.scope[SystemPromptStore].render()
        previous_event = self.log.last(MessageEvents.SystemEvent)
        previous = previous_event.content if previous_event is not None else None
        if prompt != previous:
            await self.log.append(MessageEvents.SystemEvent(prompt))
        await self._record_input(pending, decision.messages)
        observations = self.observations.drain()
        for source, message, refs in observations:
            await self.log.append(Observation.RecordedEvent(message, source, turn, step, refs))
        return True

    async def _record_input(
        self, pending: tuple[Inbox.AddedEvent, ...], accepted: tuple[Message, ...]
    ) -> None:
        accepted_ids = {message.id for message in accepted}
        if len(accepted_ids) != len(accepted) or any(
            message.role not in (Role.USER, Role.SYSTEM) for message in accepted
        ):
            raise ValueError("PreStep must return unique user or system messages")
        for item in pending:
            if item.message.id not in accepted_ids:
                await self.log.append(Inbox.RemovedEvent(item.message.id))
        for message in accepted:
            event = (
                MessageEvents.UserEvent(message)
                if isinstance(message, UserMessage)
                else MessageEvents.AppendedEvent(message)
            )
            await self.log.append(event)

    async def _assemble(
        self, settings: GenerationSettings, step: int, budget: StepBudget | None
    ) -> ModelRequest:
        request = ModelRequest(
            self.log.messages,
            self.scope[ToolRegistry].visible_definitions(self.scope),
            settings=settings,
        )
        return await self.scope.dispatch(
            PrepareRequest(self.context, request, step, budget=budget),
            default=lambda: request,
        )

    async def _resolve_action(self, action: ToolCall | ResolveDelegation) -> ToolCall:
        if isinstance(action, ToolCall):
            return action
        call = await self.scope.dispatch(action)
        if call is None:
            raise ConfigError(f"No plugin handles delegation to {action.target!r}")
        return call

    async def _action(
        self,
        start: Turn.StartedEvent,
        step: int,
        action: ToolCall | ResolveDelegation,
        *,
        budget: StepBudget | None,
        final: bool,
    ) -> bool:
        """A loop's own decision shares the tool pipeline without reserving model tokens."""
        turn = start.turn_id
        tokens = self.context.token_budget
        if (
            final
            or self.log.budget.summary_due
            or (tokens is not None and tokens.spent >= tokens.limit)
        ):
            reason = TurnOutcome.MAX_STEPS if final else TurnOutcome.TOKEN_BUDGET
            await self._end_before_request(turn, step, reason)
            return False
        request = await self._assemble(start.settings, step, budget)
        call = await self._resolve_action(action)
        requirement = request.tool_requirement
        if requirement.mode is ToolRequirementMode.NONE or requirement.name not in (
            None,
            call.name,
        ):
            raise ConfigError(f"The step's tool requirement excludes {call.name!r}")
        if not any(tool.name == call.name for tool in request.tools):
            raise ConfigError(f"Local tool {call.name!r} is outside the admitted catalog")
        if any(
            previous.id == call.id
            for message in self.log.messages
            for previous in message.tool_calls
        ):
            raise ConfigError("Local actions require a fresh tool call ID")
        await self.log.append(Step.ActionEvent(call))
        await self.tools.run((call,), messages=request.messages)
        await self.log.append(Step.EndedEvent(turn, step))
        return True

    async def _prepare_request(
        self,
        settings: GenerationSettings,
        *,
        model: Model | Exchange,
        step: int,
        budget: StepBudget | None,
        final: bool,
    ) -> ModelRequest:
        """Build the step's model request through hooks, output policy and compaction."""
        request = await self._assemble(settings, step, budget)
        if final:
            request = summary_request(request, token_summary=self.log.budget.summary_due)
        else:
            request = await self._prepare_output(request, model.info)
        if not isinstance(model, Exchange):
            request = resolve_request_settings(request, model.settings)
        request = await self.log.retain_request(request)
        strategy = self.scope.get(ContextStrategy)
        if strategy is not None and not isinstance(model, Exchange):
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

    async def _prepare_output(self, request: ModelRequest, model: ModelInfo) -> ModelRequest:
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
        record: ModelEvents.RequestedEvent,
        request: ModelRequest,
        exceeded: ContextLengthExceeded,
        *,
        model: Model | Exchange,
        turn: str,
        step: int,
        last: bool,
    ) -> None:
        """Let the context strategy reduce history once and schedule a new step, or re-raise."""
        current = self.log.current_turn()
        strategy = self.scope.get(ContextStrategy)
        if (
            isinstance(model, Exchange)
            or strategy is None
            or last
            or any(item.reason == StepOutcome.CONTEXT_LIMIT for item in current.steps)
            or any(
                isinstance(event, MessageEvents.AssistantEvent)
                for event in current.steps[-1].events
            )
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
        await self.log.append(Step.EndedEvent(turn, step, StepOutcome.CONTEXT_LIMIT))
        if record.retry_kind == RetryKind.OUTPUT_CORRECTION:
            await self._retries.finished(record, ModelAttemptOutcome.FAILED)
        await self._retries.scheduled(record, RetryKind.CONTEXT_RECOVERY)

    async def _finish_step(
        self,
        record: ModelEvents.RequestedEvent,
        response: AssistantMessage,
        request: ModelRequest,
        *,
        turn: str,
        step: int,
        budget: StepBudget | None,
        final: bool,
    ) -> None:
        """Validate output, run tools, close the step and settle output corrections."""
        try:
            results, failure = await self.outputs.validate(response, request.output_schema)
            await self.tools.run(
                response.tool_calls,
                messages=request.messages,
                results=results,
                allow_execution=not final,
            )
        except BaseException as error:
            await self._retries.finished(record, _failure_outcome(error))
            raise
        await self.log.append(Step.EndedEvent(turn, step))
        invalid = any(
            isinstance(event, Output.ValidationFailedEvent) and event.message_id == response.id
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
        if budget is not None and budget.step >= budget.last_tool_step:
            return False
        tokens = self.context.token_budget
        return tokens is None or (tokens.spent < tokens.limit and not self.log.budget.summary_due)

    async def _request(
        self, record: ModelEvents.RequestedEvent, model: Model | Exchange
    ) -> AssistantMessage:
        request = record.request
        request_id = record.request_id
        try:
            included = self.log.included_observations(request)
            await self.log.append(record)
            await self.log.append(Observation.IncludedEvent(request_id, included))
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
                await self.log.append(
                    ModelEvents.RequestFailedEvent(request_id, outcome, str(error))
                )
            raise


def _failure_outcome(error: BaseException) -> ModelAttemptOutcome:
    if isinstance(error, asyncio.CancelledError):
        return ModelAttemptOutcome.CANCELLED
    return ModelAttemptOutcome.FAILED
