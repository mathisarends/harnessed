import hashlib
import json
from collections.abc import Callable, Iterable
from enum import StrEnum
from typing import Annotated, ClassVar, Protocol, Self

from pydantic import ConfigDict, Field, TypeAdapter

from harnessed.kernel import PluginScope
from harnessed.models import Decision, ExecutionContext, Model, ToolCall
from harnessed.models.messages import RiskLevel
from harnessed.models.values import to_dict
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


class _ReviewerFactory(Protocol):
    def __call__(self, *, model: Model | str, max_risk: RiskLevel | None) -> ApprovalReviewer:
        """Build the SDK reviewer without coupling the engine to an Agent or model adapter."""
        ...


class Approvals(Plugin[ApprovalsConfig], slot="approvals", needs=(ToolRegistry,)):
    """Authorize prepared actions. Explicit defaults apply to every unmatched tool.

    A session publishes the configured recipe itself, so rules and responders
    keep the identity the application passed in.
    """

    reviewer_factory: ClassVar[_ReviewerFactory]

    def __init__(
        self,
        *,
        default: Decision | None = None,
        allow: Iterable[ToolSelector] | None = None,
        ask: Iterable[ToolSelector] = (),
        human: Iterable[ToolSelector] = (),
        deny: Iterable[ToolSelector] = (),
        approver: Approver | ApprovalCallback | None = None,
        reviewer: ApprovalReviewer | None = None,
        policy: Callable[[ToolCall], Decision | None] | None = None,
        guard: Callable[[PreparedToolCall], Decision] | None = None,
        grant_key: Callable[[ToolCall], str | None] | None = None,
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
        self.guard = guard
        self.grant_key = grant_key
        self.rules: list[tuple[StrEnum | ToolReference, Decision]] = []
        for items, decision in (
            (() if allow is None else allow, Decision.ALLOW),
            (ask, Decision.ASK),
            (human, Decision.HUMAN),
            (deny, Decision.DENY),
        ):
            if isinstance(items, str):
                raise TypeError(
                    "Approval rules require a collection of action enum members or decorated tools"
                )
            for item in items:
                self._add(tool_selector(item), decision)

    @classmethod
    def auto(
        cls,
        *,
        model: Model | str,
        allow: Iterable[ToolSelector] = (),
        human: Iterable[ToolSelector] = (),
        deny: Iterable[ToolSelector] = (),
        max_risk: RiskLevel | None = None,
        approver: Approver | ApprovalCallback | None = None,
        guard: Callable[[PreparedToolCall], Decision] | None = None,
        timeout_seconds: float = DEFAULT_APPROVALS.timeout_seconds,
    ) -> Self:
        """Review unmatched calls automatically, even when an allow list is supplied.

        The model assesses risk and authorization. The built-in policy may allow,
        deny or defer to the application approver or live UI. A deferred call
        stays blocked if nobody can answer.
        """
        return cls(
            default=Decision.ASK,
            reviewer=cls.reviewer_factory(model=model, max_risk=max_risk),
            allow=allow,
            human=human,
            deny=deny,
            approver=approver,
            guard=guard,
            timeout_seconds=timeout_seconds,
        )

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
        for selector, _ in policy.rules:
            if isinstance(selector, ToolReference):
                scope[ToolRegistry].reference(selector, owner=scope)

    def decide(self, plan: PreparedToolCall) -> Decision:
        """Apply the matching rule or fallback, then any stricter application guard."""
        decision = self._rule(plan)
        if self.guard is not None and decision is not Decision.DENY:
            return decision.restrict(self.guard(plan))
        return decision

    def _rule(self, plan: PreparedToolCall) -> Decision:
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


def grant_identity(
    call: ToolCall,
    identity: str | None,
    execution: ExecutionContext | None,
    *,
    key: Callable[[ToolCall], str | None] | None,
) -> str:
    """Bind reuse to an action, its effective target and an explicit argument boundary."""
    custom = key(call) if key is not None else None
    if custom is not None and (not isinstance(custom, str) or not custom):
        raise ValueError("grant_key must return a non-empty string or None")
    boundary = {"arguments": to_dict(call.arguments)} if custom is None else {"key": custom}
    payload = {
        "identity": identity,
        "tool": call.name if identity is None else None,
        "execution": to_dict(execution),
        **boundary,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return "grant:v1:" + hashlib.sha256(encoded).hexdigest()
