from harnessed.events import AssistantMessageEvent, InboxAddedEvent
from harnessed.sessions import SessionCommit, SessionStore, StoredSession

from .repository import (
    ConversationRepository,
    DocumentRow,
    MessageRow,
    Speaker,
)


class ConversationStore(SessionStore):
    """Translate SDK commits to application records in one repository transaction.

    The session documents and the domain message rows mapped from the commit's
    events are written together, so both always describe the same conversation.
    """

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
