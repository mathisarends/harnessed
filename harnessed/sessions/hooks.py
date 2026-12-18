from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from harnessed.events import RecordedEvent, TransientEvent
from harnessed.kernel import Emit

if TYPE_CHECKING:
    from .context import SessionContext
    from .log import SessionLog


@dataclass(frozen=True, slots=True)
class SessionPublished(Emit):
    log: SessionLog
    event: TransientEvent


@dataclass(frozen=True)
class SessionAppended(Emit):
    """Dispatched after an event is appended to the session log, before its own hooks."""

    log: SessionLog
    event: RecordedEvent


@dataclass(frozen=True)
class SessionAborting(Emit):
    """Drain session-owned background work before interruption repairs the log."""

    log: SessionLog


@dataclass(frozen=True)
class SessionOpened(Emit):
    """Observe the validated session before queued work starts.

    ``at`` is ``time.monotonic()`` at dispatch, shared by all listeners.
    """

    session: SessionContext
    at: float


@dataclass(frozen=True)
class SessionClosing(Emit):
    """Release live resources after driver shutdown, before plugin disposal.

    Explicit Session.aclose() dispatches this once. Plugins must also own cleanup
    through Scope effects for startup rollback and context teardown.
    """

    session: SessionContext
