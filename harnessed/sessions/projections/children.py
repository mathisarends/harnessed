from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace

from harnessed.events import (
    ChildActivity,
    ChildReportState,
    ChildRuntimeState,
    RecordedEvent,
    SubagentApprovalRequestedEvent,
    SubagentFinishedEvent,
    SubagentLinkedEvent,
    SubagentMessageSentEvent,
    SubagentStartedEvent,
    SubagentStatus,
    SubagentUpdatedEvent,
)
from harnessed.models import ModelUsage
from harnessed.sessions.records import ParentLink


@dataclass(frozen=True)
class ChildRun:
    """Immutable delegation snapshot; child conversation state has its own store."""

    id: str
    agent: str
    task: str
    turn_id: str
    call_id: str
    depth: int
    status: SubagentStatus = SubagentStatus.RUNNING
    text: str = ""
    usage: ModelUsage = field(default_factory=lambda: ModelUsage(0))
    fork: bool = field(default=False, kw_only=True)
    requested_token_budget: int | None = field(default=None, kw_only=True)
    background: bool = False
    runtime: ChildRuntimeState = field(default_factory=ChildRuntimeState)

    @property
    def run_id(self) -> str:
        """Stable run identity supplied by its originating tool call."""
        return self.call_id


@dataclass(frozen=True)
class ChildSession(ChildRun):
    """The initial run and subsequent runs of one specialist conversation."""

    followups: tuple[ChildRun, ...] = ()

    def __post_init__(self) -> None:
        for previous, current in zip(self.runs, self.followups, strict=False):
            if (
                previous.status is SubagentStatus.RUNNING
                or current.id != self.id
                or current.agent != self.agent
                or current.depth != self.depth
                or current.fork
            ):
                raise ValueError("A followup must continue a finished run of the same child")

    @property
    def runs(self) -> tuple[ChildRun, ...]:
        return (self, *self.followups)

    @property
    def latest(self) -> ChildRun:
        return self.followups[-1] if self.followups else self


def delegation_runs(children: Iterable[ChildSession]) -> Iterator[ChildRun]:
    for child in children:
        yield from child.runs


class ChildProjection:
    def __init__(
        self, children: Iterable[ChildSession] = (), parent: ParentLink | None = None
    ) -> None:
        self.children = {child.id: child for child in children}
        runs = list(delegation_runs(self.children.values()))
        self.calls = {run.call_id for run in runs}
        if len(self.calls) != len(runs):
            raise ValueError("Delegations require distinct call IDs")
        if parent is not None and not 1 <= parent.depth <= parent.depth_limit:
            raise ValueError("A child requires one valid parent link")
        self.parent = parent

    def validate(self, event: RecordedEvent) -> None:
        match event:
            case SubagentLinkedEvent():
                if self.parent is not None or not 1 <= event.depth <= event.depth_limit:
                    raise ValueError("A child requires one valid parent link")
            case SubagentStartedEvent():
                child = self.children.get(event.child_session_id)
                if event.followup and (
                    child is None
                    or child.latest.status is SubagentStatus.RUNNING
                    or child.agent != event.agent
                    or child.depth != event.depth
                    or event.fork
                ):
                    raise ValueError("A followup requires a terminal run of the same child")
                if (child is not None and not event.followup) or event.call_id in self.calls:
                    raise ValueError("A delegation requires distinct child and call IDs")
            case (
                SubagentFinishedEvent()
                | SubagentApprovalRequestedEvent()
                | SubagentUpdatedEvent()
                | SubagentMessageSentEvent()
            ):
                child = self.children.get(event.child_session_id)
                if child is None or child.latest.status is not SubagentStatus.RUNNING:
                    raise ValueError("A child receipt or approval requires a running child")
                if (
                    isinstance(event, SubagentFinishedEvent)
                    and event.run_id is not None
                    and event.run_id != child.latest.call_id
                ):
                    raise ValueError("Receipt belongs to another run")

    def apply(self, event: RecordedEvent) -> None:
        match event:
            case SubagentStartedEvent():
                self.calls.add(event.call_id)
                run_type = ChildRun if event.followup else ChildSession
                run = run_type(
                    event.child_session_id,
                    event.agent,
                    event.task,
                    event.turn_id,
                    event.call_id,
                    event.depth,
                    background=event.background,
                    fork=event.fork,
                    requested_token_budget=event.requested_token_budget,
                )
                if isinstance(run, ChildSession):
                    self.children[run.id] = run
                else:
                    child = self.children[run.id]
                    self.children[run.id] = replace(child, followups=(*child.followups, run))
            case SubagentFinishedEvent():
                child = self.children.get(event.child_session_id)
                if child is not None:
                    run = child.latest
                    report = run.runtime.report
                    if report is not None and report.state is ChildReportState.PENDING:
                        report = replace(report, state=ChildReportState.UNAVAILABLE)
                    updated = replace(
                        run,
                        status=event.status,
                        text=event.text,
                        usage=event.usage,
                        runtime=replace(
                            run.runtime,
                            activity=ChildActivity.FINISHED,
                            stop_reason=event.stop_reason,
                            active_tools=(),
                            report=report,
                        ),
                    )
                    self._update(child, updated)
            case SubagentUpdatedEvent():
                child = self.children[event.child_session_id]
                self._update(child, replace(child.latest, runtime=event.runtime))
            case SubagentLinkedEvent():
                self.parent = ParentLink.of(event)

    def snapshot(self) -> tuple[ChildSession, ...]:
        return tuple(self.children.values())

    def _update(self, child: ChildSession, run: ChildRun) -> None:
        if isinstance(run, ChildSession):
            self.children[child.id] = run
        else:
            self.children[child.id] = replace(child, followups=(*child.followups[:-1], run))
