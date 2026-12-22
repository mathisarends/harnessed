import hashlib
from collections.abc import Mapping

from harnessed.events import InstructionUpdate, MessageAppendedEvent, SystemMessageEvent
from harnessed.kernel import Scope
from harnessed.models import SystemMessage
from harnessed.prompts import SystemPromptStore
from harnessed.sessions.log import SessionLog


class InstructionDelivery:
    def __init__(self, scope: Scope, log: SessionLog) -> None:
        self._scope = scope
        self._log = log
        self._base: str | None = None
        self._opening: dict[str, str] = {}

    async def __call__(self) -> tuple[SystemMessage, ...]:
        store = self._scope[SystemPromptStore]
        base = store.base
        sections = store.sections()
        if self._base != base:
            await self._open(base, sections)
        current = {source: _digest(text) for source, text in sections.items()}
        updates = self._log.instruction_updates
        messages: list[SystemMessage] = []
        for source in dict.fromkeys((*self._opening, *updates, *current)):
            digest = current.get(source)
            shown = updates[source].digest if source in updates else self._opening.get(source)
            if digest == shown:
                continue
            text = _statement(source, sections.get(source), replaces=shown is not None)
            message = SystemMessage(text)
            update = InstructionUpdate(source, digest)
            await self._log.append(MessageAppendedEvent(message, instructions=update))
            messages.append(message)
        return tuple(messages)

    async def _open(self, base: str, sections: Mapping[str, str]) -> None:
        stated = self._log.instruction_updates
        opening = {source: text for source, text in sections.items() if source not in stated}
        self._base = base
        self._opening = {source: _digest(text) for source, text in opening.items()}
        prompt = "\n\n".join(part for part in (base, *opening.values()) if part)
        previous = self._log.last(SystemMessageEvent)
        if previous is None or previous.content != prompt:
            await self._log.append(SystemMessageEvent(prompt))


def _statement(source: str, text: str | None, *, replaces: bool) -> str:
    if text is None:
        return f"The instructions from {source!r} no longer apply."
    if replaces:
        return f"These instructions from {source!r} replace the earlier ones:\n\n{text}"
    return f"Instructions from {source!r}:\n\n{text}"


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
