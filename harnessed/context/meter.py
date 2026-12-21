from dataclasses import dataclass

from harnessed.kernel import Scope
from harnessed.models import Model, ModelRequest
from harnessed.sessions.log import SessionLog

from .budget import ContextBudget
from .tokens import TokenCounter, count_request


@dataclass(frozen=True, slots=True)
class ContextState:
    input_tokens: int
    reserve_tokens: int
    context_window: int | None
    turns_since_compaction: int

    @property
    def ratio(self) -> float | None:
        if self.context_window is None:
            return None
        return (self.input_tokens + self.reserve_tokens) / self.context_window


async def measure_context(
    request: ModelRequest, *, model: Model, counter: TokenCounter, scope: Scope, log: SessionLog
) -> ContextState:
    budget = scope.get(ContextBudget, ContextBudget())
    input_tokens = await count_request(counter, request)
    return ContextState(
        input_tokens,
        budget.output_reserve(request),
        budget.window_limit(model.info.context_window),
        log.uncompacted_turn_count,
    )


class ContextMeter:
    def __init__(self, scope: Scope, log: SessionLog) -> None:
        self._scope = scope
        self._log = log

    async def __call__(self, request: ModelRequest) -> ContextState:
        return await measure_context(
            request,
            model=self._scope[Model],
            counter=self._scope[TokenCounter],
            scope=self._scope,
            log=self._log,
        )
