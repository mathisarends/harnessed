from harnessed.models import UserMessage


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
        turn_id = item_id if item_id is not None else next(iter(self._open), None)
        if turn_id is None or turn_id in self._finished.values():
            return None
        current = self._open.get(turn_id, "")
        # GPT Live ends a sequence of deltas with an empty final marker.
        snapshot = cumulative or (
            final and text and (item_id is not None or text.startswith(current))
        )
        self._open[turn_id] = text if snapshot else current + text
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
