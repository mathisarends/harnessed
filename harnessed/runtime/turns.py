import asyncio
from collections.abc import Callable
from uuid import uuid4

from harnessed.events import TurnOutcome
from harnessed.kernel import Scope
from harnessed.sessions import SessionContext
from harnessed.sessions.control import SessionControl
from harnessed.sessions.log import SessionLog
from harnessed.sessions.projections.turns import Turn
from harnessed.tracing import Span, span

from .limits import Limits
from .loop import ActiveTurn, Loop
from .options import StepSettings
from .stepper import StepRunner


class TurnRunner:
    """Hand each turn of a session to the loop in its scope and trace it."""

    def __init__(
        self,
        scope: Scope,
        log: SessionLog,
        control: SessionControl,
        *,
        steps: Callable[[StepSettings], StepRunner],
        context: SessionContext,
    ) -> None:
        self.scope = scope
        self.log = log
        self.control = control
        self.context = context
        self._steps = steps
        self._trace: tuple[str, Span] | None = None

    def record_turn(self, turn: Turn) -> None:
        """Capture a turn before publication releases its execution buffers."""
        if self._trace is not None and self._trace[0] == turn.id:
            self._trace[1].set_attribute("turn", turn)

    async def run(self) -> None:
        """Drive the queued turn, or continue the open one, to its recorded end."""
        previous = self.log.open_turn
        turn_id = previous.id if previous is not None else uuid4().hex
        # Read for every turn, so a loop mounted in between drives the next one.
        loop = self.scope[Loop]
        turn = ActiveTurn(
            self.scope,
            self.log,
            self.control,
            steps=self._steps(loop.step_settings),
            context=self.context,
            id=turn_id,
        )
        with span(
            "harnessed.turn", scope=self.scope, session_id=self.log.id, turn_id=turn_id
        ) as current:
            self._trace = (turn_id, current)
            try:
                await self._drive(loop, turn)
            finally:
                try:
                    opened = self.log.open_turn
                    if opened is not None:
                        self.record_turn(opened)
                finally:
                    self._trace = None

    async def _drive(self, loop: Loop, turn: ActiveTurn) -> None:
        clock = self.log.turn_time
        allowance = self._allowance_seconds()
        if self.log.open_turn is None:
            clock.restore(0.0)
        remaining = clock.remaining_seconds(allowance)
        if remaining is not None and remaining <= 0:
            # The allowance ran out before the session closed; no further work starts.
            await self._time_out(turn)
            return
        deadline = asyncio.timeout(None)
        try:
            async with deadline:
                clock.start(allowance, deadline)
                try:
                    await loop.run_turn(turn)
                finally:
                    clock.stop()
        except TimeoutError:
            if not deadline.expired():
                raise
            await self._time_out(turn)
            return
        if not turn.ended:
            # An open turn would be handed to the loop again without end.
            raise RuntimeError(f"{type(loop).__name__}.run_turn() returned without ending the turn")

    def _allowance_seconds(self) -> float | None:
        """The active time of the open turn as it started, or that of a new turn."""
        opened = self.log.open_turn
        if opened is not None:
            return opened.start.limits.timeout_seconds
        limits = self.scope.get(Limits)
        return limits.config.timeout_seconds if limits is not None else None

    async def _time_out(self, turn: ActiveTurn) -> None:
        if not turn.ended and self.log.open_turn is None:
            await turn.start()
        await self.log.repair_interrupted(children=False, outcome=TurnOutcome.TIMEOUT)
