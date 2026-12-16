"""The storage contract between a session and the application that persists it.

The application implements two operations, ``read`` and ``write``, against its
own database or files. Harnessed owns everything else: when to write, what a
commit contains, how stored documents are decoded and how a session reopens
from them. Harnessed itself never stores anything.
"""

import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Protocol, runtime_checkable

from harnessed.errors import SessionFormatError
from harnessed.events import MessageLifetime
from harnessed.models import AssistantMessage, ToolMessage, ToolStatus
from harnessed.models.assets import AssetValue

from .checkpoint import SessionCheckpoint, StoredMessage, TurnSpan
from .commit import SessionCommit
from .documents import StoredDocument
from .files import TextValue
from .reopening import RestoredTurn
from .state import HistoryEntry

logger = logging.getLogger(__name__)

_LOST_RESULT = (
    "This tool call was interrupted and its outcome is unknown. "
    "Inspect external state before retrying."
)


@dataclass(frozen=True)
class StoredConversation:
    """A decoded session: its checkpoint, stored messages and what the model still sees."""

    checkpoint: SessionCheckpoint
    stored: tuple[StoredMessage, ...]
    context: tuple[HistoryEntry, ...]
    added: tuple[StoredMessage, ...] = ()
    """Answers to tool calls of a turn that could not be restored; not stored yet."""
    turn: RestoredTurn | None = None

    @property
    def assets(self) -> tuple[AssetValue, ...]:
        return (
            *self.checkpoint.assets,
            *(value for message in self.stored for value in message.assets),
        )

    @property
    def files(self) -> tuple[TextValue, ...]:
        return tuple(value for message in self.stored for value in message.files)

    @property
    def user_instructions(self) -> tuple[str, ...]:
        return (
            *self.checkpoint.user_instructions,
            *(m.user_instruction for m in self.stored if m.user_instruction is not None),
        )


@dataclass(frozen=True)
class StoredSession:
    """What a store holds for one session: its messages and its latest checkpoint."""

    messages: Sequence[StoredDocument]
    checkpoint: StoredDocument

    def __post_init__(self) -> None:
        object.__setattr__(self, "messages", tuple(self.messages))

    def load(self, session_id: str) -> StoredConversation:
        """Decode the documents. An unreadable checkpoint still opens the conversation."""
        checkpoint = SessionCheckpoint.salvage(self.checkpoint, session_id=session_id)
        decoded = _by_position(map(_decode_message, self.messages), session_id)
        stored = tuple(decoded[position] for position in sorted(decoded))
        if checkpoint.next_position:
            # A store that is not transactional can hold messages whose checkpoint was lost.
            stored = tuple(m for m in stored if m.position < checkpoint.next_position)
        if stored and checkpoint.next_position <= stored[-1].position:
            # The position itself was unreadable; never reuse one that is taken.
            checkpoint = replace(checkpoint, next_position=stored[-1].position + 1)
        # Count the suffix without allocating a range from an untrusted checkpoint.
        boundary = checkpoint.compacted_through
        visible = sum(message.position >= boundary for message in stored)
        if (
            visible != checkpoint.next_position - boundary
            or not set(checkpoint.retained) <= decoded.keys()
        ):
            raise SessionFormatError(f"The store lost messages of session {session_id!r}")
        if checkpoint.turn is not None:
            try:
                turn = RestoredTurn.load(checkpoint.turn, stored)
            except SessionFormatError as error:
                logger.warning("Dropped unreadable turn of session %r: %s", session_id, error)
                checkpoint = replace(checkpoint, turn=None)
            else:
                return StoredConversation(
                    checkpoint, stored, _context(checkpoint, stored), turn=turn
                )
        return _settle(checkpoint, stored)


@runtime_checkable
class SessionStore(Protocol):
    """Application-owned persistence for sessions, passed as ``agent.session(store=...)``.

    A session opened with an ``id`` reads its stored documents once and reopens
    from them. Afterwards it calls ``write`` at every durability barrier and
    waits for it to return. Child sessions write through their parent's store.
    """

    async def read(self, session_id: str) -> StoredSession | None:
        """Return all stored messages and the checkpoint, or ``None`` if unknown."""
        ...

    async def write(self, commit: SessionCommit) -> None:
        """Store the commit in one transaction.

        Append ``commit.messages`` keyed by session and position, and replace the
        stored checkpoint. Domain rows mapped from ``commit.events`` belong in the
        same transaction.
        """
        ...


def _decode_message(document: StoredDocument) -> StoredMessage:
    if isinstance(document, Mapping):
        return StoredMessage.from_dict(document)
    return StoredMessage.from_json(document)


def _by_position(messages: Iterable[StoredMessage], session_id: str) -> dict[int, StoredMessage]:
    """Index the messages; a position holds one message, even if the copies are equal."""
    decoded: dict[int, StoredMessage] = {}
    for message in messages:
        if message.position in decoded:
            raise SessionFormatError(
                f"The store returned two messages at position {message.position} "
                f"of session {session_id!r}"
            )
        decoded[message.position] = message
    return decoded


def _context(
    checkpoint: SessionCheckpoint, stored: Iterable[StoredMessage]
) -> tuple[HistoryEntry, ...]:
    """The messages the model sees, as compaction and retention left them."""
    open_turn = checkpoint.turn.start.turn_id if checkpoint.turn is not None else None
    expired = set(checkpoint.expired_files)
    visible: list[HistoryEntry] = []
    summary: HistoryEntry | None = None
    for message in stored:
        if message.summary:
            # Each compaction replaces the summary before it.
            summary = _entry(message, expired)
            continue
        if message.position < checkpoint.compacted_through and (
            message.position not in checkpoint.retained
        ):
            continue
        if message.lifetime is MessageLifetime.TURN and message.turn_id != open_turn:
            continue
        visible.append(_entry(message, expired))
    kept = _limit_observations(visible, checkpoint.observation_limit)
    return tuple(kept) if summary is None else (summary, *kept)


def _entry(message: StoredMessage, expired: set[str]) -> HistoryEntry:
    return HistoryEntry(
        message.position,
        message.message,
        message.turn_id,
        lifetime=message.lifetime,
        observation=message.observation,
        resources=tuple(ref for ref in message.resources if ref.path not in expired),
        is_input=message.is_input,
        summary=message.summary,
    )


def _limit_observations(entries: list[HistoryEntry], limit: int | None) -> list[HistoryEntry]:
    if limit is None:
        return entries
    seen: dict[str, int] = {}
    kept: list[HistoryEntry] = []
    for entry in reversed(entries):
        if entry.observation is not None:
            source = entry.observation.source
            seen[source] = seen.get(source, 0) + 1
            if seen[source] > limit:
                continue
        kept.append(entry)
    kept.reverse()
    return kept


def _settle(checkpoint: SessionCheckpoint, stored: tuple[StoredMessage, ...]) -> StoredConversation:
    """Close a turn whose checkpoint was lost, so the conversation can continue."""
    position = checkpoint.next_position
    context = _context(checkpoint, stored)
    calls: dict[str, str | None] = {}
    for entry in context:
        if isinstance(entry.message, AssistantMessage):
            calls.update((call.id, entry.turn_id) for call in entry.message.tool_calls)
        elif isinstance(entry.message, ToolMessage):
            calls.pop(entry.message.tool_call_id, None)
    added = tuple(
        StoredMessage(
            position + offset,
            ToolMessage(
                _LOST_RESULT, tool_call_id=call_id, id=call_id, status=ToolStatus.CANCELLED
            ),
            turn_id,
        )
        for offset, (call_id, turn_id) in enumerate(calls.items())
    )
    end = position + len(added)
    known = {turn.id for turn in checkpoint.turns if turn.boundary is not None}
    turns = [turn for turn in checkpoint.turns if turn.boundary is not None]
    for turn_id in dict.fromkeys(entry.turn_id for entry in (*context, *added)):
        if turn_id is not None and turn_id not in known:
            last = max(e.position for e in (*context, *added) if e.turn_id == turn_id)
            turns.append(TurnSpan(turn_id, last + 1))
    return StoredConversation(
        replace(checkpoint, next_position=end, turns=tuple(turns)),
        stored,
        (*context, *(_entry(message, set()) for message in added)),
        added,
    )
