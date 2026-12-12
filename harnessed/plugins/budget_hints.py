from dataclasses import replace
from typing import Annotated, Self

from pydantic import Field, model_validator

from harnessed.hooks import Next, PrepareRequest
from harnessed.kernel import PluginScope, hook
from harnessed.models import ModelRequest, SystemMessage
from harnessed.plugin import Plugin, PluginConfig
from harnessed.sessions.budgets import BudgetThresholds


class BudgetHintsConfig(PluginConfig):
    warn_at: Annotated[float, Field(gt=0, lt=1)] = 0.8
    summarize_at: Annotated[float, Field(gt=0, lt=1)] = 0.95

    @model_validator(mode="after")
    def check_order(self) -> Self:
        if self.warn_at >= self.summarize_at:
            raise ValueError("warn_at must be below summarize_at")
        return self


_DEFAULTS = BudgetHintsConfig()


class BudgetHints(Plugin[BudgetHintsConfig], slot="budget_hints"):
    """Warn on low tokens and reserve the last fraction for a tool-free answer."""

    def __init__(
        self,
        *,
        warn_at: float = _DEFAULTS.warn_at,
        summarize_at: float = _DEFAULTS.summarize_at,
    ) -> None:
        super().__init__(config=BudgetHintsConfig(warn_at=warn_at, summarize_at=summarize_at))

    async def setup(self, scope: PluginScope) -> None:
        scope.provide(BudgetThresholds, BudgetThresholds(self.config.summarize_at))

    @hook(PrepareRequest)
    async def _warn(self, event: PrepareRequest, next_: Next[ModelRequest]) -> ModelRequest:
        request = await next_()
        budget = event.session.token_budget
        if budget is None or (event.budget is not None and event.budget.is_final_step):
            return request
        fraction = budget.spent / budget.limit
        if not self.config.warn_at <= fraction < self.config.summarize_at:
            return request
        warning = SystemMessage(
            f"Approximately {budget.remaining:,} tokens remain for input and output. "
            "Prioritize outstanding work and prepare to conclude."
        )
        return replace(request, messages=(*request.messages, warning))
