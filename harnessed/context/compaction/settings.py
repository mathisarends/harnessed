from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from harnessed.context.meter import ContextState
from harnessed.models import Model

from .summarizer import CompactionPrompt, Summarizer


class CompactionSettings(BaseModel):
    model_config = ConfigDict(
        strict=True, extra="forbid", frozen=True, allow_inf_nan=False, hide_input_in_errors=True
    )

    keep_last_steps: Annotated[int, Field(ge=1)] = 2
    keep_user_tokens: Annotated[int, Field(ge=0)] = 20_000
    target_ratio: Annotated[float, Field(gt=0, le=1)] | None = None
    target_tokens: Annotated[int, Field(ge=1)] | None = None
    max_summary_tokens: Annotated[int, Field(ge=1)] | None = None

    @model_validator(mode="after")
    def _exclusive_targets(self) -> Self:
        if self.target_ratio is not None and self.target_tokens is not None:
            raise ValueError("target_ratio and target_tokens are mutually exclusive")
        return self


@dataclass(frozen=True, slots=True)
class CompactionPolicy:
    settings: CompactionSettings
    trigger: Callable[[ContextState], bool]
    summarizer: Summarizer | None = None
    model: Model | None = None
    prompt: CompactionPrompt | None = None
    native: bool = False
