from harnessed.errors import OutputTokenLimit
from harnessed.events import (
    AssistantMessageEvent,
    OutputValidatedEvent,
    OutputValidationFailedEvent,
    StepOutcome,
)
from harnessed.models import StopReason, TokenLimitBehavior
from harnessed.sessions.projections.turns import Step
from harnessed.tools import ErrorFormatter

from .loop import ActiveTurn, Loop
from .options import ReActLoopConfig, StepSettings

_DEFAULTS = ReActLoopConfig()


class ReActLoop(Loop[ReActLoopConfig]):
    """The built-in ReAct loop: steps, tool execution and output retries.

    It repeats model steps until the model answers without calling a tool, a
    limit is reached or a plugin continues the turn. Every default is visible
    in this signature. ``Agent(loop=...)`` places it for you.
    """

    def __init__(
        self,
        *,
        tool_timeout_seconds: float = _DEFAULTS.tool_timeout_seconds,
        max_parallel_tools: int = _DEFAULTS.max_parallel_tools,
        on_max_tokens: TokenLimitBehavior = _DEFAULTS.on_max_tokens,
        output_retries: int = _DEFAULTS.output_retries,
        error_formatter: ErrorFormatter | None = None,
    ) -> None:
        super().__init__(
            config=ReActLoopConfig(
                tool_timeout_seconds=tool_timeout_seconds,
                max_parallel_tools=max_parallel_tools,
                on_max_tokens=on_max_tokens,
                output_retries=output_retries,
            )
        )
        self.error_formatter = error_formatter

    def __repr__(self) -> str:
        fields = ", ".join(f"{name}={value!r}" for name, value in self.config)
        return f"ReActLoop({fields})"

    @property
    def step_settings(self) -> StepSettings:
        return StepSettings(
            tool_timeout_seconds=self.config.tool_timeout_seconds,
            max_parallel_tools=self.config.max_parallel_tools,
            on_max_tokens=self.config.on_max_tokens,
            output_retries=self.config.output_retries,
            error_formatter=self.error_formatter,
        )

    async def run_turn(self, turn: ActiveTurn) -> None:
        await turn.start()
        if turn.ended:
            return
        steps = turn.steps
        if steps and not await self._continues(turn, steps[-1]):
            await turn.end()
            return
        while True:
            step = await turn.step()
            if step is None:
                return
            if not await self._continues(turn, step):
                await turn.end()
                return

    async def _continues(self, turn: ActiveTurn, step: Step) -> bool:
        if step.reason == StepOutcome.CONTEXT_LIMIT:
            return True
        response = next(
            (event for event in reversed(step.events) if isinstance(event, AssistantMessageEvent)),
            None,
        )
        if response is not None and response.stop_reason == StopReason.MAX_TOKENS:
            if self.config.on_max_tokens == TokenLimitBehavior.FAIL:
                raise OutputTokenLimit("The model reached its output token limit")
            if self.config.on_max_tokens == TokenLimitBehavior.CONTINUE:
                return True
        verdicts = [
            e
            for e in step.events
            if isinstance(e, OutputValidatedEvent | OutputValidationFailedEvent)
        ]
        output_calls = {e.call_id for e in verdicts}
        invalid = any(isinstance(e, OutputValidationFailedEvent) for e in verdicts)
        if (
            step.reason == StepOutcome.INTERRUPTED
            or response is None
            or invalid
            or any(call.id not in output_calls for call in response.message.tool_calls)
        ):
            return True
        stops = await turn.may_stop()
        return not stops
