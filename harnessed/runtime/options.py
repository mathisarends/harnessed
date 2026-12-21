from collections.abc import Iterable
from dataclasses import dataclass
from typing import Annotated, TypedDict

from pydantic import Field

from harnessed.events.turn import TurnLimits
from harnessed.models import GenerationSettings, TokenLimitBehavior, UserMessage
from harnessed.plugin import PluginConfig
from harnessed.sessions.attachments import Attachment
from harnessed.tools import ErrorFormatter


class RunOptions(TypedDict, total=False):
    attachments: Iterable[Attachment]
    settings: GenerationSettings | None
    max_steps: int | None
    token_budget: int | None


@dataclass(frozen=True, slots=True, kw_only=True)
class RunRequest:
    content: str | UserMessage
    attachments: Iterable[Attachment] = ()
    settings: GenerationSettings | None = None
    max_steps: int | None = None
    token_budget: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "attachments", tuple(self.attachments))

    def limits(self) -> TurnLimits:
        return TurnLimits(self.max_steps, self.token_budget)


class ReActLoopConfig(PluginConfig):
    tool_timeout_seconds: Annotated[float, Field(gt=0)] = 30.0
    max_parallel_tools: Annotated[int, Field(ge=1)] = 4
    on_max_tokens: TokenLimitBehavior = TokenLimitBehavior.ACCEPT
    output_retries: Annotated[int, Field(ge=0)] = 2


_LOOP_DEFAULTS = ReActLoopConfig()


@dataclass(frozen=True, slots=True, kw_only=True)
class StepSettings:
    tool_timeout_seconds: float = _LOOP_DEFAULTS.tool_timeout_seconds
    max_parallel_tools: int = _LOOP_DEFAULTS.max_parallel_tools
    on_max_tokens: TokenLimitBehavior = _LOOP_DEFAULTS.on_max_tokens
    output_retries: int = _LOOP_DEFAULTS.output_retries
    error_formatter: ErrorFormatter | None = None
