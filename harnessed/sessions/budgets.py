from __future__ import annotations

import asyncio
from dataclasses import dataclass
from math import ceil


@dataclass(frozen=True, slots=True)
class TokenBudget:
    limit: int
    spent: int
    reserved: int

    @property
    def remaining(self) -> int:
        return max(0, self.limit - self.spent - self.reserved)


@dataclass(frozen=True, slots=True)
class BudgetThresholds:
    summarize_at: float


class TokenLedger:
    def __init__(
        self,
        limit: int | None,
        *,
        parent: TokenLedger | None = None,
        spent: int = 0,
        summarize_at: float | None = None,
        estimate_input: bool = False,
        parallelism: int = 1,
    ) -> None:
        self._local: _Account | None = None
        self.accounts: tuple[_Account, ...] = ()
        if parent is None:
            self.changed = asyncio.Event()
        else:
            self.accounts = parent.accounts
            self.changed = parent.changed
            estimate_input = estimate_input or parent.estimate_input
        self._parallelism = parallelism
        self._concluded = False
        self.estimate_input = estimate_input
        if limit is not None:
            self._local = _Account(limit, _work_limit(limit, summarize_at), spent)
            self.accounts = (*self.accounts, self._local)

    @property
    def snapshot(self) -> TokenBudget | None:
        return self._tightest(final=True)

    @property
    def summary_due(self) -> bool:
        local = self._local
        return local is not None and local.work_limit <= local.spent < local.limit

    @property
    def may_summarize(self) -> bool:
        return self._local is not None and self._local.work_limit < self._local.limit

    def record(self, tokens: int) -> None:
        for account in self.accounts:
            account.charge(tokens)

    def conclude(self) -> None:
        self._concluded = True

    async def reserve(
        self, input_tokens: int, max_output: int | None, *, final: bool, ceiling: int | None = None
    ) -> TokenReservation | None:
        while True:
            if self._concluded:
                return None
            budget = self._tightest(final=final)
            if budget is None or not self.estimate_input:
                if budget is not None and budget.spent >= budget.limit:
                    return None
                return TokenReservation(self, 0, max_output)
            if budget.remaining > input_tokens:
                break
            if budget.limit - budget.spent <= input_tokens:
                return None
            await self.changed.wait()

        output = budget.remaining - input_tokens
        if max_output is None:
            output = self._share(input_tokens, output)
        else:
            output = min(output, max_output)
        if ceiling is not None:
            output = min(output, ceiling)
        if output < 1:
            return None
        tokens = input_tokens + output
        for account in self.accounts:
            account.hold(tokens)
        return TokenReservation(self, tokens, output)

    def release(self, tokens: int) -> None:
        for account in self.accounts:
            account.hold(-tokens)
        self.changed.set()
        self.changed.clear()

    def _share(self, input_tokens: int, output: int) -> int:
        for account in self.accounts:
            if account is not self._local:
                share = (account.work_limit - account.spent) // self._parallelism
                if share > input_tokens:
                    output = min(output, share - input_tokens)
        return output

    def _tightest(self, *, final: bool) -> TokenBudget | None:
        budgets = (
            account.snapshot(final=final and account is self._local) for account in self.accounts
        )
        if not self.accounts:
            return None
        return min(budgets, key=lambda budget: budget.remaining)


class _Account:
    def __init__(self, limit: int, work_limit: int, spent: int) -> None:
        self.limit = limit
        self.work_limit = work_limit
        self._spent = spent
        self._reserved = 0

    @property
    def spent(self) -> int:
        return self._spent

    def snapshot(self, *, final: bool) -> TokenBudget:
        return TokenBudget(self.limit if final else self.work_limit, self._spent, self._reserved)

    def charge(self, tokens: int) -> None:
        self._spent += tokens

    def hold(self, tokens: int) -> None:
        self._reserved += tokens


@dataclass(frozen=True, slots=True)
class TokenReservation:
    ledger: TokenLedger
    tokens: int
    max_output: int | None

    def release(self) -> None:
        self.ledger.release(self.tokens)


def _work_limit(limit: int, summarize_at: float | None) -> int:
    return limit if summarize_at is None else ceil(limit * summarize_at)
