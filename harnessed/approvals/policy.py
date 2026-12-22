import hashlib
import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, ClassVar, Protocol, Self

from pydantic import ConfigDict, Field, TypeAdapter

from harnessed.errors import ConfigError, DeclarationError
from harnessed.kernel import PluginScope
from harnessed.models import Decision, ExecutionContext, Model, RiskLevel, ToolCall, to_dict
from harnessed.plugin import Plugin, PluginConfig
from harnessed.tools import (
    PreparedToolCall,
    ToolReference,
    ToolRegistry,
    ToolSelector,
    tool_selector,
)

from .responders import ApprovalCallback, ApprovalReviewer, Approver, CallbackApprover

_APPROVAL_TIMEOUT_ADAPTER = TypeAdapter(
    Annotated[float, Field(gt=0)],
    config=ConfigDict(
        title="approval_timeout", strict=True, allow_inf_nan=False, hide_input_in_errors=True
    ),
)


def validate_approval_timeout(value: float) -> None:
    _APPROVAL_TIMEOUT_ADAPTER.validate_python(value)


class ApprovalsConfig(PluginConfig):
    timeout_seconds: Annotated[float, Field(gt=0)] = 300.0


DEFAULT_APPROVALS = ApprovalsConfig()


class _ReviewerFactory(Protocol):
    def __call__(self, *, model: Model | str, max_risk: RiskLevel | None) -> ApprovalReviewer:
        """Build the SDK reviewer without coupling the engine to an Agent or model adapter."""
        ...


def _selector_snapshot(items: Iterable[ToolSelector]) -> tuple[ToolSelector, ...]:
    if isinstance(items, str):
        raise DeclarationError(
            "Approval rules require a collection of action enum members or decorated tools"
        )
    return tuple(items)


@dataclass(frozen=True, slots=True, kw_only=True)
class ApprovalRules:
    allow: Iterable[ToolSelector] | None = None
    ask: Iterable[ToolSelector] = ()
    human: Iterable[ToolSelector] = ()
    deny: Iterable[ToolSelector] = ()

    def __post_init__(self) -> None:
        if self.allow is not None:
            object.__setattr__(self, "allow", _selector_snapshot(self.allow))
        object.__setattr__(self, "ask", _selector_snapshot(self.ask))
        object.__setattr__(self, "human", _selector_snapshot(self.human))
        object.__setattr__(self, "deny", _selector_snapshot(self.deny))

    def decisions(self) -> tuple[tuple[Iterable[ToolSelector], Decision], ...]:
        return (
            (() if self.allow is None else self.allow, Decision.ALLOW),
            (self.ask, Decision.ASK),
            (self.human, Decision.HUMAN),
            (self.deny, Decision.DENY),
        )


_NO_RULES = ApprovalRules()


class Approvals(Plugin[ApprovalsConfig], slot="approvals", needs=(ToolRegistry,)):
    reviewer_factory: ClassVar[_ReviewerFactory]

    def __init__(
        self,
        *,
        default: Decision | None = None,
        rules: ApprovalRules = _NO_RULES,
        approver: Approver | ApprovalCallback | None = None,
        reviewer: ApprovalReviewer | None = None,
        policy: Callable[[ToolCall], Decision | None] | None = None,
        guard: Callable[[PreparedToolCall], Decision] | None = None,
        grant_key: Callable[[ToolCall], str | None] | None = None,
        timeout_seconds: float = DEFAULT_APPROVALS.timeout_seconds,
    ) -> None:
        default = _default_decision(default, rules)
        super().__init__(config=ApprovalsConfig(timeout_seconds=timeout_seconds))
        self.default = default
        self.reviewer = _validated_reviewer(reviewer)
        self.approver = _approver(approver)
        self.policy = policy
        self.guard = guard
        self.grant_key = grant_key
        self.selectors: list[tuple[StrEnum | ToolReference, Decision]] = []
        for items, decision in rules.decisions():
            for item in items:
                self._add(tool_selector(item), decision)

    @classmethod
    def auto(
        cls,
        *,
        model: Model | str,
        rules: ApprovalRules = _NO_RULES,
        max_risk: RiskLevel | None = None,
        approver: Approver | ApprovalCallback | None = None,
        guard: Callable[[PreparedToolCall], Decision] | None = None,
        timeout_seconds: float = DEFAULT_APPROVALS.timeout_seconds,
    ) -> Self:
        return cls(
            default=Decision.ASK,
            reviewer=cls.reviewer_factory(model=model, max_risk=max_risk),
            rules=rules,
            approver=approver,
            guard=guard,
            timeout_seconds=timeout_seconds,
        )

    def _add(self, selector: StrEnum | ToolReference, decision: Decision) -> None:
        for existing, configured in self.selectors:
            if type(existing) is type(selector) and existing == selector:
                if configured is not decision:
                    raise ConfigError("Conflicting approval rules for the same action")
                return
        self.selectors.append((selector, decision))

    async def setup(self, scope: PluginScope) -> None:
        policy = self.recipe
        scope.provide(ApprovalsConfig, policy.config)
        scope.provide(Approvals, policy)
        for selector, _ in policy.selectors:
            if isinstance(selector, ToolReference):
                scope[ToolRegistry].reference(selector, owner=scope)

    def decide(self, plan: PreparedToolCall) -> Decision:
        decision = self._rule(plan)
        if self.guard is not None and decision is not Decision.DENY:
            return decision.restrict(self.guard(plan))
        return decision

    def _rule(self, plan: PreparedToolCall) -> Decision:
        decisions = {
            decision
            for selector, decision in self.selectors
            if plan.tool is not None and plan.tool.matches(selector)
        }
        if len(decisions) > 1:
            raise ConfigError("Conflicting approval rules match this registration")
        if decisions:
            return decisions.pop()
        if self.policy is not None:
            decision = self.policy(plan.call)
            if decision is not None:
                if not isinstance(decision, Decision):
                    raise DeclarationError("Approval policies must return Decision or None")
                return decision
        if plan.tool is not None and plan.tool.dispatches:
            return Decision.ALLOW
        return self.default


def grant_identity(
    call: ToolCall,
    identity: str | None,
    execution: ExecutionContext | None,
    *,
    key: Callable[[ToolCall], str | None] | None,
) -> str:
    custom = key(call) if key is not None else None
    if custom is not None and (not isinstance(custom, str) or not custom):
        raise ConfigError("grant_key must return a non-empty string or None")
    boundary = {"arguments": to_dict(call.arguments)} if custom is None else {"key": custom}
    payload = {
        "identity": identity,
        "tool": call.name if identity is None else None,
        "execution": to_dict(execution),
        **boundary,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return "grant:v1:" + hashlib.sha256(encoded).hexdigest()


def _default_decision(default: Decision | None, rules: ApprovalRules) -> Decision:
    if default is None:
        return Decision.ALLOW if rules.allow is None else Decision.DENY
    if not isinstance(default, Decision):
        raise DeclarationError("default must be a Decision")
    return default


def _validated_reviewer(reviewer: ApprovalReviewer | None) -> ApprovalReviewer | None:
    if reviewer is not None and not isinstance(reviewer, ApprovalReviewer):
        raise DeclarationError("reviewer must implement ApprovalReviewer")
    return reviewer


def _approver(approver: Approver | ApprovalCallback | None) -> Approver | None:
    if approver is None or isinstance(approver, Approver):
        return approver
    return CallbackApprover(approver)
