from collections.abc import Callable, Iterable
from enum import StrEnum
from typing import Annotated

from pydantic import ConfigDict, Field, TypeAdapter

from harnessed.kernel import PluginScope
from harnessed.models import Decision, ToolCall
from harnessed.plugin import Plugin, PluginConfig
from harnessed.tools import PreparedToolCall, ToolRegistry
from harnessed.tools.references import ToolReference, ToolSelector, tool_selector

from .responders import ApprovalCallback, ApprovalReviewer, Approver, CallbackApprover

_APPROVAL_TIMEOUT = TypeAdapter(
    Annotated[float, Field(gt=0)],
    config=ConfigDict(
        title="approval_timeout", strict=True, allow_inf_nan=False, hide_input_in_errors=True
    ),
)


def validate_approval_timeout(value: float) -> None:
    _APPROVAL_TIMEOUT.validate_python(value)


class ApprovalsConfig(PluginConfig):
    timeout_seconds: Annotated[float, Field(gt=0)] = 300.0


DEFAULT_APPROVALS = ApprovalsConfig()


class Approvals(Plugin[ApprovalsConfig], slot="approvals", needs=(ToolRegistry,)):
    """Authorize prepared actions. Explicit defaults apply to every unmatched tool.

    A session publishes the configured recipe itself, so rules and responders
    keep the identity the application passed in.
    """

    def __init__(
        self,
        *,
        default: Decision | None = None,
        allow: Iterable[ToolSelector] | None = None,
        ask: Iterable[ToolSelector] = (),
        deny: Iterable[ToolSelector] = (),
        approver: Approver | ApprovalCallback | None = None,
        reviewer: ApprovalReviewer | None = None,
        policy: Callable[[ToolCall], Decision | None] | None = None,
        timeout_seconds: float = DEFAULT_APPROVALS.timeout_seconds,
    ) -> None:
        if default is not None and not isinstance(default, Decision):
            raise TypeError("default must be a Decision")
        if default is None:
            default = Decision.ALLOW if allow is None else Decision.DENY
        super().__init__(config=ApprovalsConfig(timeout_seconds=timeout_seconds))
        self.default = default
        if reviewer is not None and not isinstance(reviewer, ApprovalReviewer):
            raise TypeError("reviewer must implement ApprovalReviewer")
        self.reviewer = reviewer
        self.approver = (
            approver
            if approver is None or isinstance(approver, Approver)
            else CallbackApprover(approver)
        )
        self.policy = policy
        self.rules: list[tuple[StrEnum | ToolReference, Decision]] = []
        for items, decision in (
            (() if allow is None else allow, Decision.ALLOW),
            (ask, Decision.ASK),
            (deny, Decision.DENY),
        ):
            if isinstance(items, str):
                raise TypeError(
                    "Approval rules require a collection of action enum members or decorated tools"
                )
            for item in items:
                self._add(tool_selector(item), decision)

    def _add(self, selector: StrEnum | ToolReference, decision: Decision) -> None:
        for existing, configured in self.rules:
            if type(existing) is type(selector) and existing == selector:
                if configured is not decision:
                    raise ValueError("Conflicting approval rules for the same action")
                return
        self.rules.append((selector, decision))

    async def setup(self, scope: PluginScope) -> None:
        # An activation replays the constructor, which cannot re-read one-shot rule iterables.
        policy = self.recipe
        scope.provide(ApprovalsConfig, policy.config)
        scope.provide(Approvals, policy)
        if policy.approver is not None:
            scope.provide(Approver, policy.approver)
        if policy.reviewer is not None:
            scope.provide(ApprovalReviewer, policy.reviewer)
        for selector, _ in policy.rules:
            if isinstance(selector, ToolReference):
                scope[ToolRegistry].reference(selector, owner=scope)

    def decide(self, plan: PreparedToolCall) -> Decision:
        decisions = {
            decision
            for selector, decision in self.rules
            if plan.tool is not None and plan.tool.matches(selector)
        }
        if len(decisions) > 1:
            raise ValueError("Conflicting approval rules match this registration")
        if decisions:
            return decisions.pop()
        if self.policy is not None:
            decision = self.policy(plan.call)
            if decision is not None:
                if not isinstance(decision, Decision):
                    raise TypeError("Approval policies must return Decision or None")
                return decision
        return self.default
