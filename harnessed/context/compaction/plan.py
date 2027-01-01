from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Self

from harnessed.context.tokens import TokenCounter, count_content
from harnessed.events import CompactionAppliedEvent
from harnessed.models import InputOrigin, Message, ModelRequest, SystemMessage, UserMessage
from harnessed.sessions import HistoryEntry
from harnessed.sessions.log import SessionLog
from harnessed.sessions.state import outdated_instructions

_SYSTEM_PROMPT_ID = "system"


@dataclass(frozen=True, slots=True)
class CompactionPlan:
    through: int
    message_ids: frozenset[str]
    summary_ids: frozenset[str]
    outdated_ids: frozenset[str]
    earlier_ids: frozenset[str]
    user_messages: tuple[HistoryEntry, ...]
    preserve_inputs: tuple[int, ...]
    original: tuple[Message, ...]
    retained: tuple[Message, ...]
    previous: CompactionAppliedEvent | None
    includes_imported_history: bool

    @classmethod
    def of(
        cls,
        session: SessionLog,
        *,
        keep_last_steps: int,
    ) -> Self | None:
        steps = session.completed_steps
        imported = session.imported_history_boundary
        through = steps[-keep_last_steps - 1].boundary if len(steps) > keep_last_steps else imported
        if through <= session.compacted_through:
            return None
        protected_turns = {step.turn_id for step in steps[-keep_last_steps:]}
        if session.open_turn is not None:
            protected_turns.add(session.open_turn.id)
        entries = session.history_entries()
        outdated = outdated_instructions(entries)
        current = [e for e in entries if not e.summary and e.message.id not in outdated]
        earlier = [entry for entry in current if entry.position < through]
        protected = {
            entry.position for entry in earlier if _is_protected_input(entry, protected_turns)
        }
        summaries = frozenset(entry.message.id for entry in entries if entry.summary)
        others = tuple(entry for entry in earlier if entry.position not in protected)
        compacted = summaries | {entry.message.id for entry in others}
        if not compacted:
            return None
        earlier_ids = frozenset(entry.message.id for entry in entries if entry.position < through)
        replaced = compacted | (earlier_ids & outdated)
        return cls(
            through,
            replaced,
            summaries,
            outdated_ids=outdated,
            earlier_ids=earlier_ids | summaries,
            user_messages=tuple(entry for entry in others if _is_from_user(entry)),
            preserve_inputs=tuple(sorted(protected)),
            original=session.messages,
            retained=tuple(m for m in session.messages if m.id not in replaced),
            previous=session.last(CompactionAppliedEvent),
            includes_imported_history=imported > session.compacted_through,
        )

    def keeping_user_messages(self, max_tokens: int, counter: TokenCounter) -> Self:
        kept: dict[str, int] = {}
        remaining = max_tokens
        for entry in reversed(self.user_messages):
            tokens = count_content(counter, entry.message.content)
            if tokens <= remaining:
                kept[entry.message.id] = entry.position
                remaining -= tokens
        replaced = self.message_ids - kept.keys()
        if not replaced - self.outdated_ids:
            return self
        return replace(
            self,
            message_ids=replaced,
            preserve_inputs=tuple(sorted((*self.preserve_inputs, *kept.values()))),
            retained=tuple(m for m in self.original if m.id not in replaced),
        )

    def conversation(self, request: ModelRequest) -> tuple[Message, ...]:
        return request.messages[: _end_of(request.messages, self.earlier_ids)]

    def merge(self, request: ModelRequest, summary: Message) -> tuple[Message, ...]:
        original_ids = {message.id for message in self.original}
        retained_ids = {message.id for message in self.retained}
        messages = [
            message
            for message in request.messages
            if message.id not in self.summary_ids
            and (message.id not in original_ids or message.id in retained_ids)
        ]
        leading = (self.earlier_ids & retained_ids) | {_SYSTEM_PROMPT_ID}
        messages.insert(_end_of(messages, leading), summary)
        return tuple(messages)


def _end_of(messages: Iterable[Message], ids: frozenset[str]) -> int:
    return max((i for i, message in enumerate(messages, start=1) if message.id in ids), default=0)


def _is_protected_input(entry: HistoryEntry, protected_turns: set[str]) -> bool:
    message = entry.message
    if isinstance(message, SystemMessage):
        return True
    if entry.observation is not None or entry.turn_id not in protected_turns:
        return False
    return entry.is_input or isinstance(message, UserMessage)


def _is_from_user(entry: HistoryEntry) -> bool:
    message = entry.message
    return (
        isinstance(message, UserMessage)
        and message.origin is InputOrigin.USER
        and entry.observation is None
    )
