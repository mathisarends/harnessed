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


@dataclass(frozen=True, slots=True)
class SessionAppended(Emit):
    log: SessionLog
    event: RecordedEvent


@dataclass(frozen=True, slots=True)
class SessionAborting(Emit):
    log: SessionLog


@dataclass(frozen=True, slots=True)
class SessionOpened(Emit):
    session: SessionContext
    at: float


@dataclass(frozen=True, slots=True)
class SessionClosing(Emit):
    session: SessionContext
