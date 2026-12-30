import asyncio
import sqlite3
from dataclasses import dataclass
from enum import StrEnum
from threading import Lock

from harnessed.events import AssistantMessageEvent, InboxAddedEvent
from harnessed.sessions import SessionCommit, SessionStore, StoredSession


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


class ConversationStore(SessionStore):
    def __init__(self, repository: ConversationRepository) -> None:
        self._repository = repository

    async def read(self, session_id: str) -> StoredSession | None:
        stored = await self._repository.fetch(session_id)
        if stored is None:
            return None
        return StoredSession(stored.documents, stored.checkpoint)

    async def write(self, commit: SessionCommit) -> None:
        rows: list[MessageRow] = []
        for event in commit.events:
            match event:
                case InboxAddedEvent(message=message):
                    rows.append(MessageRow(message.id, Speaker.CUSTOMER, message.text))
                case AssistantMessageEvent(message=message):
                    rows.append(MessageRow(message.id, Speaker.AGENT, message.text))
        documents = tuple(
            DocumentRow(message.position, message.to_json().encode("utf-8"))
            for message in commit.messages
        )
        await self._repository.commit(
            commit.session_id,
            checkpoint=commit.checkpoint.to_json().encode("utf-8"),
            documents=documents,
            messages=tuple(rows),
        )
