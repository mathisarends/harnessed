from typing import Annotated

from pydantic import Field, PositiveInt

from harnessed.events.turn import FinalStepPolicy, TurnLimits
from harnessed.plugin import Plugin, PluginConfig


class LimitsConfig(PluginConfig):
    max_steps: PositiveInt | None = None
    token_budget: PositiveInt | None = None
    timeout_seconds: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None = None
    final_step: FinalStepPolicy = FinalStepPolicy.NONE


class Limits(Plugin[LimitsConfig], slot="limits", provides=True):
    """Ceilings for each new turn. Its token allowance is shared with its descendants."""

    def __init__(
        self,
        *,
        max_steps: int | None = None,
        token_budget: int | None = None,
        timeout_seconds: float | None = None,
        final_step: FinalStepPolicy = FinalStepPolicy.NONE,
    ) -> None:
        super().__init__(
            config=LimitsConfig(
                max_steps=max_steps,
                token_budget=token_budget,
                timeout_seconds=timeout_seconds,
                final_step=final_step,
            )
        )

    def resolve(self, requested: TurnLimits) -> TurnLimits:
        """A per-run override may narrow either dimension independently."""
        return TurnLimits(
            max_steps=_smaller(self.config.max_steps, requested.max_steps),
            token_budget=_smaller(self.config.token_budget, requested.token_budget),
        )


def _smaller(configured: int | None, requested: int | None) -> int | None:
    if configured is None:
        return requested
    if requested is None:
        return configured
    return min(configured, requested)
