import asyncio
import sqlite3
from dataclasses import dataclass
from enum import StrEnum
from threading import Lock


class Speaker(StrEnum):
    CUSTOMER = "customer"
    AGENT = "agent"


@dataclass(frozen=True, slots=True)
class MessageRow:
    key: str
    speaker: Speaker
    text: str


@dataclass(frozen=True, slots=True)
class DocumentRow:
    position: int
    body: bytes


@dataclass(frozen=True, slots=True)
class StoredConversation:
    checkpoint: bytes
    documents: tuple[bytes, ...]


class ConversationRepository:
    """Application-owned SQLite example, independent of the SDK and its models.

    ``conversations`` holds each session's latest checkpoint and ``documents``
    its stored messages, keyed by position. ``messages`` is the application's
    own view of the conversation. The caller owns the connection. A lock lets
    worker threads share this demo's single connection; a backend normally
    obtains a connection from its own pool.
    """

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection
        self._lock = Lock()
        self._connection.executescript(
            """
            CREATE TABLE conversations (
                key TEXT PRIMARY KEY,
                checkpoint BLOB NOT NULL
            );
            CREATE TABLE documents (
                conversation TEXT NOT NULL,
                position INTEGER NOT NULL,
                body BLOB NOT NULL,
                PRIMARY KEY (conversation, position)
            );
            CREATE TABLE messages (
                conversation TEXT NOT NULL,
                key TEXT NOT NULL,
                speaker TEXT NOT NULL,
                text TEXT NOT NULL,
                PRIMARY KEY (conversation, key)
            );
            """
        )

    async def fetch(self, key: str) -> StoredConversation | None:
        return await asyncio.to_thread(self._fetch, key)

    async def messages(self, key: str) -> tuple[MessageRow, ...]:
        return await asyncio.to_thread(self._messages, key)

    async def commit(
        self,
        key: str,
        *,
        checkpoint: bytes,
        documents: tuple[DocumentRow, ...],
        messages: tuple[MessageRow, ...],
    ) -> None:
        await asyncio.to_thread(
            self._commit, key, checkpoint=checkpoint, documents=documents, messages=messages
        )

    def _fetch(self, key: str) -> StoredConversation | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT checkpoint FROM conversations WHERE key = ?", (key,)
            ).fetchone()
            if row is None:
                return None
            documents = self._connection.execute(
                "SELECT body FROM documents WHERE conversation = ? ORDER BY position", (key,)
            ).fetchall()
            return StoredConversation(bytes(row[0]), tuple(bytes(item[0]) for item in documents))

    def _messages(self, key: str) -> tuple[MessageRow, ...]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT key, speaker, text FROM messages WHERE conversation = ? ORDER BY rowid",
                (key,),
            ).fetchall()
            return tuple(MessageRow(str(row[0]), Speaker(row[1]), str(row[2])) for row in rows)

    def _commit(
        self,
        key: str,
        *,
        checkpoint: bytes,
        documents: tuple[DocumentRow, ...],
        messages: tuple[MessageRow, ...],
    ) -> None:
        with self._lock, self._connection:
            for message in messages:
                self._connection.execute(
                    """INSERT INTO messages VALUES (?, ?, ?, ?)
                    ON CONFLICT (conversation, key) DO UPDATE
                    SET speaker = excluded.speaker, text = excluded.text""",
                    (key, message.key, message.speaker, message.text),
                )
            for document in documents:
                self._connection.execute(
                    "INSERT INTO documents VALUES (?, ?, ?)",
                    (key, document.position, document.body),
                )
            self._connection.execute(
                """INSERT INTO conversations VALUES (?, ?)
                ON CONFLICT (key) DO UPDATE SET checkpoint = excluded.checkpoint""",
                (key, checkpoint),
            )
        # Exiting the connection context commits every table; exceptions roll all back.
