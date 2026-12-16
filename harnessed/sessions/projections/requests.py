from harnessed.events import (
    AssistantMessageEvent,
    ModelRequestedEvent,
    ModelRequestFailedEvent,
    ModelUsageRecordedEvent,
    RecordedEvent,
)
from harnessed.models import ModelRequest, ModelUsage
from harnessed.models.model import sum_usage
from harnessed.sessions.checkpoint import TurnCheckpoint


class RequestProjection:
    """Track current-turn model requests and session usage.

    Requests are released with their turn; usage persists.
    """

    def __init__(self) -> None:
        self._requests: list[ModelRequest] = []
        self._by_id: dict[str, ModelRequest | None] = {}
        self._finished: set[str] = set()
        self._snapshot: tuple[ModelRequest, ...] | None = None
        self.model_request_count = 0
        self._usage: ModelUsage | None = None

    @property
    def requests(self) -> tuple[ModelRequest, ...]:
        if self._snapshot is None:
            self._snapshot = tuple(self._requests)
        return self._snapshot

    @property
    def usage(self) -> ModelUsage:
        return self._usage if self._usage is not None else ModelUsage(0)

    def request(self, request_id: str) -> ModelRequest | None:
        return self._by_id.get(request_id)

    def finished(self, request_id: str) -> bool:
        return request_id in self._finished

    def unfinished(self) -> tuple[str, ...]:
        return tuple(request_id for request_id in self._by_id if request_id not in self._finished)

    def restore(self, turn: TurnCheckpoint) -> None:
        self.model_request_count = turn.model_requests
        self._usage = turn.usage
        step = turn.latest
        if step is not None and step.request is not None:
            # The request ID survives. The original prompt and tool definitions do not.
            self._by_id[step.request.id] = None
            if step.reply is not None or step.outcome is not None:
                self._finished.add(step.request.id)

    def apply(self, event: RecordedEvent) -> None:
        match event:
            case ModelRequestedEvent():
                self.model_request_count += 1
                self._requests.append(event.request)
                self._by_id[event.request_id] = event.request
                self._snapshot = None
            case AssistantMessageEvent() | ModelRequestFailedEvent():
                self._finished.add(event.request_id)
            case ModelUsageRecordedEvent():
                self._usage = (
                    event.usage if self._usage is None else sum_usage((self._usage, event.usage))
                )

    def release_turn(self) -> None:
        self._requests.clear()
        self._by_id.clear()
        self._finished.clear()
        self._snapshot = None
