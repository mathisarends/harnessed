from collections import OrderedDict, deque
from collections.abc import Generator
from contextlib import contextmanager

from harnessed.errors import SessionStateError

_SESSION_LIMIT = 128
_DELEGATION_LIMIT = 256
_TRANSCRIPT_LIMIT = 1024


class SubmittedRequests:
    def __init__(self) -> None:
        self._delegations: deque[str] = deque(maxlen=_DELEGATION_LIMIT)
        self._words: OrderedDict[str, None] = OrderedDict()

    def remember(self, delegation_id: str, event_ids: tuple[str, ...]) -> None:
        self._delegations.append(delegation_id)
        for event_id in event_ids:
            self._words[event_id] = None
            if len(self._words) > _TRANSCRIPT_LIMIT:
                self._words.popitem(last=False)

    def contains(self, delegation_id: str) -> bool:
        return delegation_id in self._delegations

    def consumed(self, event_id: str) -> bool:
        return event_id in self._words


class ReplayHistory:
    def __init__(self) -> None:
        self._active: set[str] = set()
        self._detached: OrderedDict[str, SubmittedRequests] = OrderedDict()

    @contextmanager
    def open(self, session_id: str, *, owned: bool) -> Generator[SubmittedRequests]:
        if session_id in self._active:
            raise SessionStateError("This Live session already has a voice conversation")
        self._active.add(session_id)
        submitted = self._detached.pop(session_id, None)
        if submitted is None or owned:
            submitted = SubmittedRequests()
        try:
            yield submitted
        finally:
            self._active.remove(session_id)
            if not owned:
                self._detached[session_id] = submitted
                if len(self._detached) > _SESSION_LIMIT:
                    self._detached.popitem(last=False)
