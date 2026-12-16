import json
from collections.abc import Awaitable, Callable

from harnessed.events import RecordedEvent
from harnessed.sessions import (
    HistoryEntry,
    SessionCheckpoint,
    SessionCommit,
    SessionStore,
    StoredDocument,
    StoredMessage,
    StoredSession,
)


class CommitRecorder(SessionStore):
    """An application-owned session store that keeps every delivered commit.

    It stores each session like a database would: one row per message, keyed by
    its position, and the latest checkpoint. Documents are JSON text, or JSON
    objects with ``documents=True``, like text and JSONB columns.
    """

    def __init__(self, *, documents: bool = False) -> None:
        self.commits: list[SessionCommit] = []
        self.before: Callable[[SessionCommit], None] | None = None
        self.messages: dict[str, dict[int, StoredDocument]] = {}
        self.checkpoints: dict[str, StoredDocument] = {}
        self._documents = documents

    async def write(self, commit: SessionCommit) -> None:
        if self.before is not None:
            self.before(commit)
        rows = self.messages.setdefault(commit.session_id, {})
        for message in commit.messages:
            assert message.position not in rows, "A stored message must never be written again"
            rows[message.position] = message.to_dict() if self._documents else message.to_json()
        checkpoint = commit.checkpoint
        self.checkpoints[commit.session_id] = (
            checkpoint.to_dict() if self._documents else checkpoint.to_json()
        )
        self.commits.append(commit)

    async def read(self, session_id: str) -> StoredSession | None:
        return self.stored(session_id) if session_id in self.checkpoints else None

    def put(self, session_id: str, stored: StoredSession) -> None:
        """Store documents captured earlier, as if the session had stopped there."""
        rows = map(StoredMessage.from_json, map(_text, stored.messages))
        self.messages[session_id] = {row.position: row.to_json() for row in rows}
        self.checkpoints[session_id] = stored.checkpoint

    def stored(self, session_id: str) -> StoredSession:
        rows = self.messages[session_id]
        return StoredSession(
            [rows[position] for position in sorted(rows)], self.checkpoints[session_id]
        )

    def checkpoint(self, session_id: str) -> SessionCheckpoint:
        return self.stored(session_id).load(session_id).checkpoint

    def history(self, session_id: str) -> tuple[HistoryEntry, ...]:
        """The conversation the model would see after reopening."""
        return self.stored(session_id).load(session_id).context

    def events(self, session_id: str | None = None) -> list[RecordedEvent]:
        """Every event handed over with a commit, in order."""
        return [
            event
            for commit in self.commits
            if session_id is None or commit.session_id == session_id
            for event in commit.events
        ]

    def __contains__(self, session_id: str) -> bool:
        return session_id in self.checkpoints

    def session_ids(self) -> list[str]:
        return list(self.checkpoints)


class Writes(SessionStore):
    """A store that hands every commit to ``write`` and holds no sessions."""

    def __init__(self, write: Callable[[SessionCommit], Awaitable[None]]) -> None:
        self._write = write

    async def read(self, session_id: str) -> StoredSession | None:
        return None

    async def write(self, commit: SessionCommit) -> None:
        await self._write(commit)


def _text(document: StoredDocument) -> str | bytes:
    return document if isinstance(document, str | bytes) else json.dumps(dict(document))
