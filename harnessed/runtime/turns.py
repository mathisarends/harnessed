from collections.abc import Callable
from contextlib import ExitStack
from uuid import uuid4

from harnessed.kernel import Scope
from harnessed.sessions import SessionContext
from harnessed.sessions.log import SessionLog
from harnessed.sessions.turns import Turn
from harnessed.tracing import Span, span

from .control import SessionControl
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
        step_spans = ExitStack()
        turn = ActiveTurn(
            self.scope,
            self.log,
            self.control,
            steps=self._steps(loop.step_settings),
            context=self.context,
            spans=step_spans,
            id=turn_id,
        )
        with span(
            "harnessed.turn", scope=self.scope, session_id=self.log.id, turn_id=turn_id
        ) as current:
            self._trace = (turn_id, current)
            try:
                # Closes the span of a step that a failing loop left open.
                with step_spans:
                    await loop.run_turn(turn)
                if not turn.ended:
                    # An open turn would be handed to the loop again without end.
                    raise RuntimeError(
                        f"{type(loop).__name__}.run_turn() returned without ending the turn"
                    )
            finally:
                try:
                    opened = self.log.open_turn
                    if opened is not None:
                        self.record_turn(opened)
                finally:
                    self._trace = None
