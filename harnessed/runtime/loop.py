from collections.abc import Generator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import replace

from pydantic import BaseModel

from harnessed.events import TurnEndedEvent, TurnOutcome, TurnStartedEvent
from harnessed.events.turn import FinalStepPolicy, TurnLimits
from harnessed.kernel import Scope
from harnessed.models import (
    AssistantMessage,
    GenerationSettings,
    Model,
    ModelInfo,
    ModelRequest,
    ModelUsage,
    ToolCall,
    ToolResult,
)
from harnessed.sessions import SessionContext
from harnessed.sessions.log import SessionLog
from harnessed.sessions.turns import Step, recorded_usage
from harnessed.tracing import span

from .control import SessionControl
from .hooks import BeforeNextStep, StepBudget, TurnStopping
from .options import StepSettings
from .plugin import Plugin
from .step_limit import StepLimit
from .stepper import StepRunner


class ActiveTurn:
    """The turn a loop drives: it starts the turn, runs its steps and ends it.

    Every record of the turn is written by these operations, so a turn that was
    interrupted under one loop can be repaired and continued by another.

    ``step()`` runs a whole step. A loop that answers a step itself composes it
    from ``open_step()``, one of ``respond()`` or ``record()``, ``call_tools()``
    and ``close_step()``.
    """

    def __init__(
        self,
        scope: Scope,
        log: SessionLog,
        control: SessionControl,
        *,
        steps: StepRunner,
        context: SessionContext,
        spans: ExitStack,
        id: str,
    ) -> None:
        self.id = id
        self._scope = scope
        self._log = log
        self._control = control
        self._steps = steps
        self._context = context
        # Owned by the turn's runner, which closes a step span the loop left open.
        self._spans = spans
        self._start: TurnStartedEvent | None = None
        self._next_step = 1
        self._open_budget: StepBudget | None = None
        self._stepping = False
        self._ended = False

    @property
    def ended(self) -> bool:
        """Whether the end of the turn is recorded."""
        return self._ended

    @property
    def steps(self) -> tuple[Step, ...]:
        """The steps recorded so far, including those from before an interruption."""
        turn = self._log.current_turn()
        return turn.steps

    @property
    def spent_tokens(self) -> int:
        """Input and output tokens billed so far in this turn, compaction included."""
        events = self._log.current_turn().events
        usage = recorded_usage(events)
        return usage.total_tokens

    async def start(self) -> TurnStartedEvent:
        """Start the turn or restore its recorded budget and next step."""
        if self._start is not None:
            return self._start
        previous = self._log.open_turn
        if previous is None:
            start = self._queued_start()
            await self._log.append(start)
        else:
            start = previous.start
            self._next_step = len(previous.steps) + 1
            if (
                previous.steps
                and start.final_step is FinalStepPolicy.SUMMARIZE
                and previous.steps[-1].number == start.limits.max_steps
            ):
                await self.end(TurnOutcome.MAX_STEPS)
        self._start = start
        return start

    async def step(self) -> Step | None:
        """Run one model step with its tools, or return None when the turn ends."""
        request = await self.open_step()
        if request is None:
            return None
        reply = await self.respond(request)
        if reply is not None:
            await self.call_tools(reply.tool_calls)
            await self.close_step()
        if self._ended:
            return None
        return self.steps[-1]

    async def open_step(self) -> ModelRequest | None:
        """Start the next step and return the request prepared for it.

        Pending input passes ``PreStep`` and is recorded. The request holds the
        history and visible tools after ``PrepareRequest``, fitted to the
        session's model by the output contract and context strategy when there
        is one. Returns None when a limit, a policy or rejected input ended the
        turn instead.

        While a step is open and unanswered, this returns its request again, so
        a loop that could not answer can leave the step to another loop.
        """
        start = self._start
        if start is None:
            raise RuntimeError("Start the turn before running a step")
        if self._stepping:
            return self._steps.pending_request()
        if self._ended:
            return None
        step = self._next_step
        budget = StepBudget.for_step(start, step)
        await self._control.checkpoint()
        await self._scope.settle()
        outcome = await self._step_outcome(start, step, budget=budget)
        if outcome is not None:
            await self.end(outcome)
            return None
        self._spans.enter_context(self._step_span(step))
        request = await self._steps.open(start, step, budget=budget)
        if request is None:
            self._spans.close()
            self._ended = True
            return None
        self._open_budget = budget
        self._stepping = True
        return request

    async def respond(
        self, request: ModelRequest, *, model: Model | None = None
    ) -> AssistantMessage | None:
        """Send the request to the session's model, or to ``model``, and record the reply.

        The request is sent as given, so a loop may change the prepared one.
        Returns None when the context strategy shortened the history after an
        overflow: that step is closed, and the next ``open_step()`` retries.
        """
        reply = await self._steps.respond(request, model=model)
        if reply is None:
            await self._leave_step()
        return reply

    async def record(
        self,
        request: ModelRequest,
        reply: AssistantMessage,
        *,
        model: ModelInfo,
        usage: ModelUsage | None = None,
    ) -> None:
        """Record a reply the loop obtained itself, in place of ``respond()``.

        ``request`` is what the reply answers and ``model`` names what produced
        it, so the step reads in the log like one a model answered.
        """
        await self._steps.record(request, reply, model=model, usage=usage)

    async def call_tools(self, calls: Sequence[ToolCall]) -> tuple[ToolResult, ...]:
        """Run tool calls of the step's reply and return their results in order.

        Each call passes tool policy, approvals, ``ExecuteTool`` and
        ``ReviewToolResult`` and is recorded. A call the reply did not make is
        rejected, as is one that already ran.
        """
        return await self._steps.call_tools(calls)

    async def close_step(self) -> Step:
        """Record the end of the answered step and return it.

        Every tool call of the reply must have run. Raises
        ``OutputValidationError`` once the turn's output retries are used up.
        """
        await self._steps.close()
        step = self.steps[-1]
        await self._leave_step()
        return step

    async def may_stop(self) -> bool:
        """Ask whether the turn may end here.

        Input steered into the turn and a plugin answering ``TurnStopping`` each
        require another step.
        """
        if self._log.has_step_wakeup:
            return False
        continuation = await self._scope.dispatch(TurnStopping(self._context))
        return not (continuation or self._log.has_step_wakeup)

    async def end(self, outcome: TurnOutcome = TurnOutcome.COMPLETED) -> None:
        """Record the outcome and remove the turn's queued input if it was rejected."""
        await self._log.append(TurnEndedEvent(self.id, outcome))
        self._ended = True

    async def _leave_step(self) -> None:
        """Advance past a closed step and end the turn after its reserved summary."""
        budget = self._open_budget
        self._spans.close()
        self._stepping = False
        self._next_step += 1
        await self._control.checkpoint()
        if budget is not None and budget.is_final_step:
            await self.end(TurnOutcome.MAX_STEPS)

    async def _step_outcome(
        self, start: TurnStartedEvent, step: int, *, budget: StepBudget | None
    ) -> TurnOutcome | None:
        if budget is not None and budget.remaining_steps == 0:
            return TurnOutcome.MAX_STEPS
        token_budget = start.limits.token_budget
        if token_budget is not None and self.spent_tokens >= token_budget:
            return TurnOutcome.TOKEN_BUDGET
        if step == 1:
            return None
        return await self._scope.dispatch(BeforeNextStep(self._context, step, budget))

    def _queued_start(self) -> TurnStartedEvent:
        candidates = self._log.inbox.next_turn or self._log.inbox.next_step
        first = candidates[0] if candidates else None
        limits = first.limits if first is not None else TurnLimits()
        policy = self._scope.get(StepLimit)
        final_step = FinalStepPolicy.NONE
        if policy is not None:
            final_step = policy.config.final_step
            if limits.max_steps is None:
                limits = replace(limits, max_steps=policy.config.max_steps)
        return TurnStartedEvent(
            self.id,
            first.message.id if first is not None else None,
            first.settings if first is not None else GenerationSettings(),
            output_schema=first.output_schema if first is not None else None,
            limits=limits,
            final_step=final_step,
        )

    @contextmanager
    def _step_span(self, step: int) -> Generator[None]:
        with span(
            "harnessed.step",
            scope=self._scope,
            session_id=self._log.id,
            turn_id=self.id,
            step=step,
        ) as current:
            try:
                yield
            finally:
                opened = self._log.open_turn
                if opened is not None and opened.id == self.id and len(opened.steps) == step:
                    current.set_attribute("step_snapshot", opened.steps[-1])


class Loop[ConfigT: BaseModel](Plugin[ConfigT], slot="loop", provides=True):
    """Decide which steps a turn runs and when it ends; fills the ``loop`` slot.

    The session reads the loop at the start of every turn, so a loop mounted
    later drives the following turns. ``ReActLoop`` is the built-in loop.
    """

    @property
    def step_settings(self) -> StepSettings:
        """How this loop's steps run tools and correct output, read once per turn."""
        return StepSettings()

    async def run_turn(self, turn: ActiveTurn) -> None:
        """Start ``turn``, run its steps and record its end before returning."""
        raise NotImplementedError
