from typing import Annotated, Self

from pydantic import Field, PositiveInt, model_validator

from harnessed.events.turn import FinalStepPolicy, TurnLimits
from harnessed.plugin import Plugin, PluginConfig


class LimitsConfig(PluginConfig):
    max_steps: PositiveInt | None = None
    default_steps: PositiveInt | None = None
    token_budget: PositiveInt | None = None
    timeout_seconds: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None = None
    final_step: FinalStepPolicy = FinalStepPolicy.NONE

    @model_validator(mode="after")
    def _default_within_ceiling(self) -> Self:
        if (
            self.default_steps is not None
            and self.max_steps is not None
            and self.default_steps > self.max_steps
        ):
            raise ValueError("default_steps cannot exceed max_steps")
        return self


class Limits(Plugin[LimitsConfig], slot="limits", provides=True):
    def __init__(
        self,
        *,
        max_steps: int | None = None,
        default_steps: int | None = None,
        token_budget: int | None = None,
        timeout_seconds: float | None = None,
        final_step: FinalStepPolicy = FinalStepPolicy.NONE,
    ) -> None:
        super().__init__(
            config=LimitsConfig(
                max_steps=max_steps,
                default_steps=default_steps,
                token_budget=token_budget,
                timeout_seconds=timeout_seconds,
                final_step=final_step,
            )
        )

    def resolve(self, requested: TurnLimits) -> TurnLimits:
        steps = requested.max_steps
        if steps is None:
            steps = self.config.default_steps
        return TurnLimits(
            max_steps=_smaller(self.config.max_steps, steps),
            token_budget=_smaller(self.config.token_budget, requested.token_budget),
            timeout_seconds=self.config.timeout_seconds,
        )


def _smaller(configured: int | None, requested: int | None) -> int | None:
    if configured is None:
        return requested
    if requested is None:
        return configured
    return min(configured, requested)
