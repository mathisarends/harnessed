from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from harnessed.models import ModelInfo, ModelRequest, ModelResponse


@dataclass(frozen=True, slots=True)
class Exchange:
    """One loop-owned response source, valid only for the admitted step."""

    info: ModelInfo
    respond: Callable[[ModelRequest], Awaitable[ModelResponse]]
