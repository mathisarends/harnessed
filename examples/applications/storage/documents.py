from dataclasses import dataclass, field

from pydantic import JsonValue


@dataclass(frozen=False, slots=True)
class ConversationRow:
    checkpoint: dict[str, JsonValue]
    messages: dict[int, dict[str, JsonValue]] = field(default_factory=dict)

    @property
    def message_count(self) -> int:
        return len(self.messages)


class DocumentRepository:
    def __init__(self) -> None:
        self._rows: dict[str, ConversationRow] = {}

    async def fetch(self, key: str) -> ConversationRow | None:
        return self._rows.get(key)

    async def save(
        self,
        key: str,
        *,
        messages: dict[int, dict[str, JsonValue]],
        checkpoint: dict[str, JsonValue],
    ) -> None:
        row = self._rows.setdefault(key, ConversationRow(checkpoint))
        row.messages.update(messages)
        row.checkpoint = checkpoint
