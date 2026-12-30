import asyncio
import sqlite3
from threading import Lock

from harnessed.sessions import SessionCommit, SessionStore, StoredSession


class SQLiteSessions(SessionStore):
    """A complete session store: one row per message and one checkpoint per session.

    The application owns the connection. The lock lets worker threads share it;
    a backend normally takes a connection from its own pool.
    """

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection
        self._lock = Lock()
        self._connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS session_messages (
                session TEXT NOT NULL,
                position INTEGER NOT NULL,
                body TEXT NOT NULL,
                PRIMARY KEY (session, position)
            );
            CREATE TABLE IF NOT EXISTS session_checkpoints (
                session TEXT PRIMARY KEY,
                body TEXT NOT NULL
            );
            """
        )

    async def read(self, session_id: str) -> StoredSession | None:
        return await asyncio.to_thread(self._read, session_id)

    async def write(self, commit: SessionCommit) -> None:
        messages = [(m.position, m.to_json()) for m in commit.messages]
        checkpoint = commit.checkpoint.to_json()
        await asyncio.to_thread(self._write, commit.session_id, messages, checkpoint)

    def _read(self, session: str) -> StoredSession | None:
        with self._lock:
            checkpoint = self._connection.execute(
                "SELECT body FROM session_checkpoints WHERE session = ?", (session,)
            ).fetchone()
            if checkpoint is None:
                return None
            messages = self._connection.execute(
                "SELECT body FROM session_messages WHERE session = ? ORDER BY position", (session,)
            ).fetchall()
        documents = [str(message[0]) for message in messages]
        return StoredSession(documents, str(checkpoint[0]))

    def _write(self, session: str, messages: list[tuple[int, str]], checkpoint: str) -> None:
        rows = [(session, position, body) for position, body in messages]
        # Leaving the connection context commits both tables; an exception rolls both back.
        with self._lock, self._connection:
            self._connection.executemany("INSERT INTO session_messages VALUES (?, ?, ?)", rows)
            self._connection.execute(
                "INSERT INTO session_checkpoints VALUES (?, ?) "
                "ON CONFLICT (session) DO UPDATE SET body = excluded.body",
                (session, checkpoint),
            )
