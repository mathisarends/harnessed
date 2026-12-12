from harnessed.events import ControlState, Session
from harnessed.sessions import SessionRecovery, SessionSnapshot, SessionState


def snapshot(marker: str = "", *, sequence: int = 0) -> SessionSnapshot:
    return SessionSnapshot(
        session_id="session",
        sequence=sequence,
        state=SessionState(plugin_values={"marker": marker}),
        control=Session.ControlChangedEvent(ControlState.ACTIVE),
    )


def recovery(marker: str = "") -> SessionRecovery:
    return SessionRecovery(snapshot(marker))
