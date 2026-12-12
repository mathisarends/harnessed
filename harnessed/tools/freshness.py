from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from harnessed.errors import ApprovalUnavailable


@dataclass(frozen=True)
class ReviewValidity:
    instructions: tuple[str, ...]
    current: Callable[[], tuple[str, ...]]

    def check(self) -> None:
        if self.instructions != self.current():
            raise ApprovalUnavailable(
                "User instructions changed during approval; request a fresh review"
            )

    def retain(self) -> None:
        self.check()
        checks = _checks.get()
        if checks is not None:
            checks.append(self)


_checks: ContextVar[list[ReviewValidity] | None] = ContextVar("review_validity", default=None)


@contextmanager
def review_scope(*, inherit: bool = False) -> Generator[None]:
    """Carry parent and local approvals with this scheduled call through dispatch."""
    if inherit and _checks.get() is not None:
        yield
        return
    token = _checks.set([])
    try:
        yield
    finally:
        _checks.reset(token)


def validate_reviews() -> None:
    checks = _checks.get()
    if checks is not None:
        for review in checks:
            review.check()
