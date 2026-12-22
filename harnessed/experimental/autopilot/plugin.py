import logging
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, nullcontext
from dataclasses import dataclass, replace
from json import dumps
from types import get_original_bases
from typing import Any, Concatenate, cast, get_args, get_origin, overload, override

from pydantic import BaseModel, ConfigDict, ValidationError

from harnessed.errors import ConfigError, DeclarationError, ProviderError
from harnessed.events import ModelUsageRecordedEvent
from harnessed.hooks import (
    Next,
    OutputDecision,
    PrepareOutput,
    PrepareRequest,
    PriceUsage,
    StreamModel,
)
from harnessed.kernel import PluginScope, PluginState, hook, needs
from harnessed.models import (
    ModelInfo,
    ModelRequest,
    ModelStream,
    ToolCall,
    ToolMessage,
    ToolRequirementMode,
    ToolStatus,
    UsagePurpose,
    UserMessage,
    to_dict,
)
from harnessed.plugin import Plugin
from harnessed.sessions import SessionContext, SessionValue
from harnessed.sessions.log import SessionLog
from harnessed.tools import ToolError, ToolRegistry
from harnessed.tools.references import call_arguments, tool_reference

from .decisions import Inquiry, Response, native, resolve_model
from .events import AutopilotDecisionEvent
from .questions import Question
from .steps import (
    AUTOPILOT_TOOL,
    DecidedStream,
    PastAction,
    is_autopilot_call,
    latest_message,
    new_call_id,
    past_actions,
    report_message,
    without_reported_steps,
)

logger = logging.getLogger(__name__)

_DESCRIPTION = (
    "Hand a task to the autopilot. It takes the next steps on its own, one tool call at a time, "
    "and reports back when the task is done or when it needs you."
)


@dataclass(frozen=True, slots=True)
class HandOff:
    reason: str


@dataclass(frozen=True, slots=True)
class Done:
    report: str


class Assignment(BaseModel):
    model_config = ConfigDict(frozen=True)

    task: str
    turn_id: str
    active: bool = True


class Autopilot[TaskT: BaseModel](Plugin, slot="autopilot"):
    emits = (AutopilotDecisionEvent,)

    _session = needs(SessionContext)
    _log = needs(SessionLog)
    _assignment = SessionValue(Assignment, key="harnessed.autopilot")
    _decided = PluginState[ToolCall | None](lambda: None)
    _asked = PluginState[list[Inquiry]](list)
    _seen = PluginState[set[str]](set)
    _unresolved = PluginState[set[str]](set)
    _failed = PluginState[bool](lambda: False)

    def __init__(
        self, model: str | native.DecisionModel, *, description: str = _DESCRIPTION
    ) -> None:
        super().__init__()
        self._model = resolve_model(model)
        self._description = description
        self._task_type = _task_type(type(self))

    async def next_action(self, task: TaskT) -> ToolCall | HandOff | Done:
        raise NotImplementedError

    @overload
    async def decide[A](
        self,
        state: Mapping[str, object] | BaseModel,
        questions: Question[A],
        *,
        recent_actions: Sequence[object] | None = None,
    ) -> A: ...

    @overload
    async def decide[A, B](
        self,
        state: Mapping[str, object] | BaseModel,
        questions: tuple[Question[A], Question[B]],
        *,
        recent_actions: Sequence[object] | None = None,
    ) -> tuple[A, B]: ...

    @overload
    async def decide[A, B, C](
        self,
        state: Mapping[str, object] | BaseModel,
        questions: tuple[Question[A], Question[B], Question[C]],
        *,
        recent_actions: Sequence[object] | None = None,
    ) -> tuple[A, B, C]: ...

    @overload
    async def decide[A, B, C, D](
        self,
        state: Mapping[str, object] | BaseModel,
        questions: tuple[Question[A], Question[B], Question[C], Question[D]],
        *,
        recent_actions: Sequence[object] | None = None,
    ) -> tuple[A, B, C, D]: ...

    @overload
    async def decide[A](
        self,
        state: Mapping[str, object] | BaseModel,
        questions: Sequence[Question[A]],
        *,
        recent_actions: Sequence[object] | None = None,
    ) -> tuple[A, ...]: ...

    async def decide(
        self,
        state: Mapping[str, object] | BaseModel,
        questions: Question[object] | Sequence[Question[object]],
        *,
        recent_actions: Sequence[object] | None = None,
    ) -> object:
        if isinstance(questions, Sequence):
            return await self._ask(state, tuple(questions), recent_actions)
        (answer,) = await self._ask(state, (questions,), recent_actions)
        return answer

    @staticmethod
    def call[**P](
        method: Callable[Concatenate[Any, P], Any], /, *args: P.args, **kwargs: P.kwargs
    ) -> ToolCall:
        if args:
            raise DeclarationError("Pass tool arguments by name")
        reference = tool_reference(method)
        return ToolCall(reference.name, call_arguments(reference, dict(kwargs)))

    def recent(self, count: int) -> tuple[PastAction, ...]:
        if count < 1:
            raise ConfigError("recent() needs a count of at least 1")
        return past_actions(self._log.messages)[-count:]

    @override
    async def setup(self, scope: PluginScope) -> None:
        await scope.enter(self._model)

        async def assign(task: BaseModel) -> str:
            stored = task.model_dump_json(by_alias=True, round_trip=True)
            assignment = Assignment(task=stored, turn_id=self._log.current_turn().id)
            await self._assignment.set(assignment)
            self._seen.clear()
            return "The autopilot takes the next step."

        assign.__annotations__ = {"task": self._task_type, "return": str}
        scope[ToolRegistry].register(
            assign,
            name=AUTOPILOT_TOOL,
            description=self._description,
            params=self._task_type,
            idempotent=True,
        )

    @hook(PrepareRequest)
    async def _take_step(self, event: PrepareRequest, next_: Next[ModelRequest]) -> ModelRequest:
        request = await next_()
        self._decided = None
        self._asked.clear()
        decision = await self._decide_step(event)
        if isinstance(decision, ToolCall):
            self._decided = replace(decision, id=new_call_id())
            sent = tuple(UserMessage(inquiry.text) for inquiry in self._asked)
            return ModelRequest(sent, settings=request.settings)
        if decision is not None:
            request = await self._report(decision, request)
        messages = without_reported_steps(request.messages, self._log.history_entries())
        return replace(request, messages=messages)

    @hook(PrepareOutput)
    async def _defer_output(
        self, _event: PrepareOutput, next_: Next[OutputDecision]
    ) -> OutputDecision:
        if self._decided is not None:
            return OutputDecision.DEFER
        return await next_()

    @hook(StreamModel)
    async def _answer(
        self, event: StreamModel, next_: Next[AbstractAsyncContextManager[ModelStream]]
    ) -> AbstractAsyncContextManager[ModelStream]:
        call = self._decided
        if call is None or event.request.tool_requirement.mode is ToolRequirementMode.NONE:
            return await next_()
        return nullcontext(DecidedStream(call))

    async def _ask(
        self,
        state: Mapping[str, object] | BaseModel,
        questions: tuple[Question[object], ...],
        recent_actions: Sequence[object] | None,
    ) -> tuple[object, ...]:
        if not questions:
            raise ConfigError("decide() needs at least one question")
        requests = tuple(question.request() for question in questions)
        inquiry = Inquiry.of(state, requests, recent_actions)
        self._warn_about_paths(inquiry)
        response = await inquiry.ask(self._model)
        self._asked.append(inquiry)
        await self._record(inquiry, response)
        return tuple(
            question.read(answer)
            for question, answer in zip(questions, response.answers, strict=True)
        )

    async def _decide_step(self, event: PrepareRequest) -> ToolCall | HandOff | Done | None:
        assignment = self._assignment.get()
        if (
            assignment is None
            or not assignment.active
            or assignment.turn_id != self._log.current_turn().id
        ):
            return None
        latest = latest_message(self._log.history_entries())
        if not isinstance(latest, ToolMessage) or self._must_summarize(event):
            return None
        if is_autopilot_call(latest.tool_call_id) and latest.status is not ToolStatus.OK:
            return HandOff("The last action did not succeed.")
        decision = await self._next_decision(assignment)
        if isinstance(decision, ToolCall):
            if self._must_summarize(event):
                return None
            if self._repeats(decision):
                return HandOff(
                    "The same situation led to the same action again, so it changes nothing."
                )
        return decision

    async def _next_decision(self, assignment: Assignment) -> ToolCall | HandOff | Done:
        try:
            task = cast(TaskT, self._task_type.model_validate_json(assignment.task))
        except ValidationError:
            logger.warning("The stored autopilot task no longer matches its type")
            return Done("The stored task no longer matches the autopilot's task type.")
        try:
            decision = await self.next_action(task)
        except ToolError as error:
            return HandOff(str(error))
        except ProviderError as error:
            logger.warning("The decision model failed: %s", error)
            failed_before = self._failed
            self._failed = True
            reason = "The decision model did not answer."
            return Done(reason) if failed_before else HandOff(reason)
        self._failed = False
        if not isinstance(decision, ToolCall | HandOff | Done):
            raise DeclarationError("next_action must return a ToolCall, HandOff or Done")
        return decision

    def _must_summarize(self, event: PrepareRequest) -> bool:
        final = event.budget is not None and event.budget.is_final_step
        return final or self._log.budget.summary_due

    def _repeats(self, call: ToolCall) -> bool:
        if not self._asked:
            return False
        situations = [inquiry.situation for inquiry in self._asked]
        step = dumps([situations, call.name, to_dict(call.arguments)], sort_keys=True)
        if step in self._seen:
            return True
        self._seen.add(step)
        return False

    async def _report(self, decision: HandOff | Done, request: ModelRequest) -> ModelRequest:
        match decision:
            case HandOff():
                text = decision.reason
                active = True
            case Done():
                text = decision.report
                active = False
        report = report_message(text, self._log.history_entries(), active=active)
        await self._session.append_message(report)
        if not active:
            await self._assignment.update(_ended)
        return request.append_message(report)

    async def _record(self, inquiry: Inquiry, response: Response) -> None:
        usage = response.usage
        await self._session.emit(
            AutopilotDecisionEvent(
                dict(inquiry.state),
                inquiry.questions_json(),
                response.answers_json(),
                response.model,
                usage.input_tokens,
            )
        )
        info = ModelInfo(self._model.model_name, provider=self._model.system)
        purpose = UsagePurpose.DECISION
        priced = await self.scope.dispatch(PriceUsage(usage, info, purpose), default=lambda: usage)
        self._log.spend_tokens(priced.total_tokens)
        await self._log.append(ModelUsageRecordedEvent(priced, purpose=purpose, model=info))

    def _warn_about_paths(self, inquiry: Inquiry) -> None:
        for path in inquiry.unresolved_paths():
            if path not in self._unresolved:
                self._unresolved.add(path)
                logger.warning("Instructions point to `%s`, which the state does not have", path)


def _task_type(plugin: type[Autopilot]) -> type[BaseModel]:
    for owner in plugin.__mro__:
        for base in get_original_bases(owner):
            origin = get_origin(base)
            if isinstance(origin, type) and issubclass(origin, Autopilot):
                for argument in get_args(base):
                    if isinstance(argument, type) and issubclass(argument, BaseModel):
                        return argument
    raise DeclarationError(f"{plugin.__name__} must declare its task: Autopilot[YourTask]")


def _ended(assignment: Assignment | None) -> Assignment | None:
    return None if assignment is None else assignment.model_copy(update={"active": False})
