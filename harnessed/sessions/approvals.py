from typing import NamedTuple

from harnessed.approvals.policy import Approval, ApprovalState, approval_transition
from harnessed.events import DurableEvent


class ApprovalProjection:
    """Index approval records by request, tool call and persistent grant.

    Grants and unresolved requests survive a turn boundary; resolved one-off
    decisions and the per-call index are released with the turn.
    """

    def __init__(self) -> None:
        self._records: dict[str, Approval] = {}
        self._by_call: dict[str, dict[str, Approval]] = {}
        self._grants: dict[_GrantKey, Approval] = {}
        self._state: ApprovalState | None = ApprovalState(())

    @property
    def state(self) -> ApprovalState:
        if self._state is None:
            self._state = ApprovalState.from_records(self._records.values())
        return self._state

    def record(self, request_id: str) -> Approval | None:
        return self._records.get(request_id)

    def grant(self, tool: str, *, scope: str) -> Approval | None:
        return self._grants.get(_GrantKey(scope, tool))

    def latest(self, call_id: str) -> Approval | None:
        return next(reversed(self._by_call.get(call_id, {}).values()), None)

    def transition(self, event: DurableEvent) -> Approval | None:
        """Validate the approval change this event makes without recording it."""
        return approval_transition(self._records, event)

    def apply(self, approval: Approval) -> None:
        self._records[approval.request_id] = approval
        self._index_grant(approval)
        self._by_call.setdefault(approval.request.call.id, {})[approval.request_id] = approval
        self._state = None

    def release_turn(self) -> None:
        grants = {grant.request_id for grant in self._grants.values()}
        self._records = {
            key: record
            for key, record in self._records.items()
            if key in grants or record.resolution is None
        }
        self._by_call.clear()
        self._state = None

    def _index_grant(self, record: Approval) -> None:
        key = _GrantKey(
            record.request.scope,
            record.request.identity
            if record.request.identity is not None
            else record.request.call.name,
        )
        if record.is_grant:
            self._grants[key] = record
        elif (grant := self._grants.get(key)) is not None and grant.request_id == record.request_id:
            del self._grants[key]


class _GrantKey(NamedTuple):
    scope: str
    tool: str
