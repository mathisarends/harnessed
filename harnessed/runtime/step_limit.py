from typing import Annotated

from pydantic import Field

from harnessed.events.turn import FinalStepPolicy
from harnessed.plugin import Plugin, PluginConfig


class StepLimitConfig(PluginConfig):
    max_steps: Annotated[int, Field(ge=1)]
    final_step: FinalStepPolicy = FinalStepPolicy.NONE


class StepLimit(Plugin[StepLimitConfig], slot="step_limit", provides=True):
    """Bound each new turn unless its input supplies a different limit.

    The session records the effective budget so resuming uses the original policy.
    """

    def __init__(
        self, *, max_steps: int, final_step: FinalStepPolicy = FinalStepPolicy.NONE
    ) -> None:
        config = StepLimitConfig(max_steps=max_steps, final_step=final_step)
        super().__init__(config=config)
