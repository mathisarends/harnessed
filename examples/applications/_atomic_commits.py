from examples.applications._atomic_repository import (
    ConversationRepository,
    DocumentRow,
    MessageRow,
    Speaker,
)
from harnessed.events import AssistantMessageEvent, InboxAddedEvent
from harnessed.sessions import SessionCommit, SessionStore, StoredSession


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
            if isinstance(event, InboxAddedEvent):
                rows.append(MessageRow(event.message.id, Speaker.CUSTOMER, event.message.text))
            elif isinstance(event, AssistantMessageEvent):
                rows.append(MessageRow(event.message.id, Speaker.AGENT, event.message.text))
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
