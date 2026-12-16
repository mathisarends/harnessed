from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import NamedTuple, Self

from harnessed.events import (
    ApprovalRequestedEvent,
    ApprovalResolvedEvent,
    ApprovalRevokedEvent,
    ApprovalStatus,
    RecordedEvent,
)
from harnessed.models import ApprovalSource, Decision
from harnessed.sessions.records import ApprovalGrant, PendingApproval


@dataclass(frozen=True)
class Approval:
    request: ApprovalRequestedEvent
    resolution: ApprovalResolvedEvent | None = None
    revoked: bool = False

    @property
    def request_id(self) -> str:
        return self.request.request_id

    @property
    def pending(self) -> bool:
        return self.resolution is None

    @property
    def decision(self) -> Decision | None:
        return self.resolution.decision if self.resolution is not None else None

    @property
    def is_grant(self) -> bool:
        return (
            not self.revoked
            and self.resolution is not None
            and self.resolution.remember
            and self.request.grant_id is None
        )


@dataclass(frozen=True, init=False)
class ApprovalState:
    records: tuple[Approval, ...]

    @classmethod
    def from_records(cls, records: Iterable[Approval]) -> Self:
        snapshot = object.__new__(cls)
        object.__setattr__(snapshot, "records", tuple(records))
        return snapshot

    def __init__(self, events: Iterable[RecordedEvent]) -> None:
        records: dict[str, Approval] = {}
        for event in events:
            record = _approval_transition(records, event)
            if record is not None:
                records[record.request_id] = record
        object.__setattr__(self, "records", tuple(records.values()))

    @property
    def pending(self) -> tuple[Approval, ...]:
        return tuple(record for record in self.records if record.pending)

    @property
    def grants(self) -> tuple[Approval, ...]:
        return tuple(record for record in self.records if record.is_grant)

    @property
    def pending_records(self) -> tuple[PendingApproval, ...]:
        return tuple(PendingApproval.of(record.request) for record in self.pending)

    @property
    def grant_records(self) -> tuple[ApprovalGrant, ...]:
        return tuple(ApprovalGrant.of(record.request, record.resolution) for record in self.grants)


def _approval_transition(records: Mapping[str, Approval], event: RecordedEvent) -> Approval | None:
    match event:
        case ApprovalRequestedEvent():
            if event.request_id in records:
                raise ValueError("Duplicate approval request_id")
            if event.grant_id is not None:
                grant = records.get(event.grant_id)
                if (
                    grant is None
                    or not grant.is_grant
                    or grant.request.scope != event.scope
                    or grant.request.identity != event.identity
                    or (event.identity is None and grant.request.call.name != event.call.name)
                ):
                    raise ValueError(
                        "Cached approval must reference an active grant for its tool and scope"
                    )
            return Approval(event)
        case ApprovalResolvedEvent():
            record = records.get(event.request_id)
            if record is None or not record.pending:
                raise ValueError("Approval resolution requires a pending request")
            if record.request.human and (event.remember or event.source is ApprovalSource.REVIEWER):
                raise ValueError("Human confirmation requires a one-off user answer")
            if record.request.grant_id is not None and event.status == ApprovalStatus.ANSWERED:
                grant = records[record.request.grant_id]
                if not grant.is_grant or not event.remember:
                    raise ValueError("Cached approval grant is no longer active")
            return replace(record, resolution=event)
        case ApprovalRevokedEvent():
            record = records.get(event.request_id)
            if record is None or not record.is_grant:
                raise ValueError("Approval revocation requires an active remembered grant")
            return replace(record, revoked=True)
    return None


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

    def transition(self, event: RecordedEvent) -> Approval | None:
        """Validate the approval change this event makes without recording it."""
        return _approval_transition(self._records, event)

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
