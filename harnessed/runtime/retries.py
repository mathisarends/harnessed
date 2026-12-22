from harnessed.events import (
    ModelAttemptFinishedEvent,
    ModelAttemptStartedEvent,
    ModelRequestedEvent,
    ModelRetryScheduledEvent,
    StepOutcome,
)
from harnessed.models import ModelAttemptOutcome, ModelInfo, ModelRequest, RetryKind, RetryReason
from harnessed.sessions.checkpoint import RequestCheckpoint
from harnessed.sessions.log import SessionLog

from .options import StepSettings
from .requests import prefix_change


class RequestRetries:
    def __init__(self, log: SessionLog, options: StepSettings) -> None:
        self.log = log
        self.options = options

    def request(
        self, request: ModelRequest, request_id: str, model: ModelInfo
    ) -> ModelRequestedEvent:
        change = prefix_change(self.log, request, model)
        steps = self.log.current_turn().steps
        previous = steps[-2] if len(steps) > 1 else None
        if previous is not None and previous.reason == StepOutcome.CONTEXT_LIMIT:
            kind = RetryKind.CONTEXT_RECOVERY
        elif previous is not None and request.output_schema is not None and previous.rejected:
            kind = RetryKind.OUTPUT_CORRECTION
        else:
            kind = None
        prior = previous.attempt if previous is not None and kind is not None else None
        if kind is None or prior is None:
            return ModelRequestedEvent(
                request, model=model, request_id=request_id, prefix_change=change
            )
        return ModelRequestedEvent(
            request,
            model=model,
            request_id=request_id,
            retry_group_id=prior.retry_group_id if prior.retry_kind == kind else prior.id,
            retry_kind=kind,
            attempt=prior.attempt + 1 if prior.retry_kind == kind else 2,
            max_retries=self._limit(prior, kind),
            prefix_change=change,
        )

    async def started(self, request: ModelRequestedEvent) -> None:
        if request.retry_kind is not None and request.retry_group_id is not None:
            await self.log.publish(
                ModelAttemptStartedEvent(
                    request.request_id,
                    request.retry_group_id,
                    retry_kind=request.retry_kind,
                    attempt=request.attempt,
                    max_retries=request.max_retries,
                )
            )

    async def scheduled(self, request: RequestCheckpoint, kind: RetryKind) -> None:
        await self.finished(request, ModelAttemptOutcome.RETRYING, kind=kind)
        await self.log.publish(
            ModelRetryScheduledEvent(
                request.id,
                request.retry_group_id
                if request.retry_kind == kind and request.retry_group_id
                else request.id,
                retry_kind=kind,
                attempt=request.attempt if request.retry_kind == kind else 1,
                max_retries=self._limit(request, kind),
                reason=RetryReason.CONTEXT_LIMIT
                if kind == RetryKind.CONTEXT_RECOVERY
                else RetryReason.OUTPUT_VALIDATION,
            )
        )

    def _limit(self, request: RequestCheckpoint, kind: RetryKind) -> int:
        if kind == RetryKind.CONTEXT_RECOVERY:
            return 1
        if request.retry_kind == kind and request.max_retries is not None:
            return request.max_retries
        prior_failures = max(0, self.log.current_turn().output_failures - 1)
        return max(0, self.options.output_retries - prior_failures)

    async def finished(
        self,
        request: RequestCheckpoint,
        outcome: ModelAttemptOutcome,
        *,
        kind: RetryKind | None = None,
    ) -> None:
        kind = kind or request.retry_kind
        if kind is None:
            return
        await self.log.publish(
            ModelAttemptFinishedEvent(
                request.id,
                request.retry_group_id
                if request.retry_kind == kind and request.retry_group_id
                else request.id,
                retry_kind=kind,
                attempt=request.attempt if request.retry_kind == kind else 1,
                max_retries=self._limit(request, kind),
                outcome=outcome,
                reason=RetryReason.CONTEXT_LIMIT
                if kind == RetryKind.CONTEXT_RECOVERY
                else RetryReason.OUTPUT_VALIDATION,
            )
        )
