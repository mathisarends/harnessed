from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace

from pydantic import BaseModel

from harnessed.children import ChildSessionRequest
from harnessed.events import Turn, TurnOutcome
from harnessed.events.turn import FinalStepPolicy, TurnLimits
from harnessed.hooks import BeforeNextStep, StepBudget, TurnStopping
from harnessed.kernel import Scope
from harnessed.models import GenerationSettings
from harnessed.plugin import Plugin
from harnessed.sessions import SessionContext, TurnStart
from harnessed.sessions.budgets import BudgetThresholds, TokenLedger
from harnessed.sessions.control import SessionControl
from harnessed.sessions.log import SessionLog
from harnessed.sessions.projections.turns import Step
from harnessed.tracing import span

from .limits import Limits
from .options import StepSettings
from .step_limit import StepLimit
from .stepper import StepRunner


class ActiveTurn:
    """The turn a loop drives: it starts the turn, runs its steps and ends it.

    Every record of the turn is written by these operations, so a turn that was
    interrupted under one loop can be repaired and continued by another.
    """

    def __init__(
        self,
        scope: Scope,
        log: SessionLog,
        control: SessionControl,
        *,
        steps: StepRunner,
        context: SessionContext,
        id: str,
    ) -> None:
        self.id = id
        self._scope = scope
        self._log = log
        self._control = control
        self._steps = steps
        self._context = context
        self._start: TurnStart | None = None
        self._next_step = 1
        self._ended = False

    @property
    def ended(self) -> bool:
        """Whether the end of the turn is recorded."""
        return self._ended

    @property
    def steps(self) -> tuple[Step, ...]:
        """The answered steps so far, including those from before an interruption.

        A model call that was interrupted before its answer is not listed, so a
        loop decides as if it never ran. ``may_stop`` is false until it is repeated.
        """
        return tuple(step for step in self._recorded_steps if not step.unanswered)

    @property
    def _recorded_steps(self) -> tuple[Step, ...]:
        turn = self._log.current_turn()
        return turn.steps

    @property
    def spent_tokens(self) -> int:
        """Input and output tokens billed so far in this turn, compaction included."""
        turn = self._log.current_turn()
        return turn.usage.total_tokens

    async def start(self) -> TurnStart:
        """Start the turn, or continue the recorded start of an interrupted one.

        A new turn records ``Turn.StartedEvent`` with the resolved limits. A
        continued turn records nothing and restores its budget and next step.
        Both return the start as ``session.turns[-1].start`` reads it, and a
        repeated call returns the same value.
        """
        if self._start is not None:
            return self._start
        previous = self._log.open_turn
        if previous is None:
            event = self._queued_start()
            start = TurnStart.of(event)
            self._begin_budget(start)
            await self._log.append(event)
        else:
            start = previous.start
            spent = start.prior_tokens + self.spent_tokens
            for child in self._log.children:
                spent += sum(
                    run.usage.total_tokens for run in child.runs if run.turn_id == start.turn_id
                )
            self._begin_budget(start, spent=spent)
            await self._finish_open_step(start)
            self._next_step = len(self._recorded_steps) + 1
            if (
                start.final_step is FinalStepPolicy.SUMMARIZE
                and self._allowance(self._next_step) - 1 == start.limits.max_steps
            ):
                await self.end(TurnOutcome.MAX_STEPS)
        self._start = start
        return start

    async def step(self) -> Step | None:
        """Run one model step with its tools, or return None when the turn ends."""
        start = self._start
        if start is None:
            raise RuntimeError("Start the turn before running a step")
        if self._ended:
            return None
        step = self._next_step
        budget = StepBudget.for_step(start, self._allowance(step))
        await self._control.checkpoint()
        await self._scope.settle()
        outcome = await self._step_outcome(step, budget=budget)
        if outcome is not None:
            await self.end(outcome)
            return None
        with self._step_span(step):
            ran = await self._steps.run(start, step, budget=budget)
        if not ran:
            self._ended = True
            return None
        self._next_step += 1
        await self._control.checkpoint()
        if budget is not None and budget.is_final_step:
            await self.end(TurnOutcome.MAX_STEPS)
            return None
        return self.steps[-1]

    async def may_stop(self) -> bool:
        """Ask whether the turn may end here.

        Input steered into the turn, a model call without its answer and a plugin
        answering ``TurnStopping`` each require another step.
        """
        steps = self._recorded_steps
        if self._log.has_step_wakeup or (steps and steps[-1].unanswered):
            return False
        continuation = await self._scope.dispatch(TurnStopping(self._context))
        return not (continuation or self._log.has_step_wakeup)

    async def end(self, outcome: TurnOutcome = TurnOutcome.COMPLETED) -> None:
        """Record the outcome and remove the turn's queued input if it was rejected."""
        await self._log.append(Turn.EndedEvent(self.id, outcome))
        self._ended = True

    async def _finish_open_step(self, start: TurnStart) -> None:
        """Settle the tool calls of a step that was interrupted after the model's answer."""
        steps = self._recorded_steps
        if not steps or steps[-1].closed:
            return
        step = steps[-1]
        budget = StepBudget.for_step(start, self._allowance(step.number))
        with self._step_span(step.number):
            await self._steps.resume(start, step, budget=budget)

    def _allowance(self, step: int) -> int:
        """Count a step against the limit; repeating an interrupted model call is free."""
        return step - sum(item.unanswered for item in self._recorded_steps)

    async def _step_outcome(self, step: int, *, budget: StepBudget | None) -> TurnOutcome | None:
        if budget is not None and budget.remaining_steps == 0:
            return TurnOutcome.MAX_STEPS
        if step == 1:
            return None
        tokens = self._context.token_budget
        if tokens is not None and tokens.spent >= tokens.limit:
            return TurnOutcome.TOKEN_BUDGET
        return await self._scope.dispatch(BeforeNextStep(self._context, step, budget))

    def _begin_budget(self, start: TurnStart, *, spent: int = 0) -> None:
        continuation = self._log.notification_budget(start.input_id)
        if continuation is not None:
            self._log.budget = continuation
            return
        child = self._scope.get(ChildSessionRequest)
        thresholds = self._scope.get(BudgetThresholds)
        self._log.budget = TokenLedger(
            start.limits.token_budget,
            parent=child.parent_budget if child is not None else None,
            parallelism=child.parallelism if child is not None else 1,
            spent=spent,
            summarize_at=thresholds.summarize_at if thresholds is not None else None,
            estimate_input=Limits in self._scope or thresholds is not None,
        )

    def _queued_start(self) -> Turn.StartedEvent:
        candidates = self._log.inbox.next_turn or self._log.inbox.next_step
        first = candidates[0] if candidates else None
        limits = first.limits if first is not None else TurnLimits()
        policy = self._scope.get(StepLimit)
        ceilings = self._scope.get(Limits)
        final_step = FinalStepPolicy.NONE
        if ceilings is not None:
            limits = ceilings.resolve(limits)
            final_step = ceilings.config.final_step
        elif policy is not None:
            final_step = policy.config.final_step
            if limits.max_steps is None:
                limits = replace(limits, max_steps=policy.config.max_steps)
        input_id = first.message.id if first is not None else None
        continuation = self._log.notification_budget(input_id)
        prior = continuation.snapshot if continuation is not None else None
        if prior is not None:
            limits = replace(limits, token_budget=prior.limit)
        return Turn.StartedEvent(
            self.id,
            input_id,
            first.settings if first is not None else GenerationSettings(),
            output_schema=first.output_schema if first is not None else None,
            limits=limits,
            final_step=final_step,
            prior_tokens=prior.spent if prior is not None else 0,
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
