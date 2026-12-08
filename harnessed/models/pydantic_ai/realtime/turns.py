from uuid import uuid4

from harnessed.models.messages import UserMessage

from .transcripts import fold_transcript


class SpokenTurns:
    """Collect each spoken user turn's transcript into one user message.

    Providers that name their input items say which turn a transcript belongs
    to. A transcript without an item belongs to the oldest turn still waiting
    for its transcript, the order in which such providers deliver them.
    """

    def __init__(self) -> None:
        self._open: dict[str, str] = {}
        self._finished: dict[str, str] = {}

    def started(self, turn_id: str) -> None:
        self._open.setdefault(turn_id, "")

    def transcribed(
        self, text: str, *, item_id: str | None, final: bool, cumulative: bool
    ) -> UserMessage | None:
        """Add transcript text; return the turn's message once its transcript is final."""
        turn_id = item_id if item_id is not None else next(iter(self._open), uuid4().hex)
        if turn_id in self._finished.values():
            return None
        current = self._open.get(turn_id, "")
        if cumulative:
            self._open[turn_id] = text
        else:
            self._open[turn_id] = fold_transcript(current, text, final=final).text
        if not final:
            return None
        return self._finish(turn_id)

    def closed(self, turn_id: str) -> UserMessage | None:
        """End a turn that gets no more transcript; return its message if it said anything."""
        if turn_id not in self._open:
            return None
        return self._finish(turn_id)

    def turn_of(self, message_id: str) -> str | None:
        """The spoken turn a delivered message records."""
        return self._finished.get(message_id)

    def _finish(self, turn_id: str) -> UserMessage | None:
        text = self._open.pop(turn_id).strip()
        if not text:
            return None
        message = UserMessage(text)
        self._finished[message.id] = turn_id
        return message
