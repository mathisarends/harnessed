from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from typing import Self
from uuid import uuid4

from harnessed.errors import (
    ApprovalUnavailable,
    ConfigError,
    DeclarationError,
    NotFoundError,
)
from harnessed.events import (
    ApprovalNeededEvent,
    ApprovalRequestedEvent,
    ApprovalResolvedEvent,
    ApprovalRevokedEvent,
    ApprovalStatus,
)
from harnessed.kernel import Bail, Priority, Scope
from harnessed.models import (
    ApprovalResponse,
    ApprovalSource,
    Decision,
    ExecutionContext,
    ReviewOutcome,
    ToolCall,
)
from harnessed.sessions import ApprovalGrant, PendingApproval, SessionContext
from harnessed.sessions.control import SessionControl
from harnessed.sessions.hooks import SessionAppended
from harnessed.sessions.log import SessionLog
from harnessed.tools import suspend_tool_execution
from harnessed.tools.freshness import ReviewValidity, review_scope, validate_reviews
from harnessed.tracing import span

from .hooks import RequestApproval
from .policy import (
    DEFAULT_APPROVALS,
    Approvals,
    ApprovalsConfig,
    grant_identity,
    validate_approval_timeout,
)
from .responders import PARENT_APPROVER, ApprovalReviewer, ApprovalReviewRequest, Approver

logger = logging.getLogger(__name__)

_NO_RESPONDER = "No approval responder answered the request"


@dataclass(frozen=True, slots=True)
class _HumanRequest(Bail[ApprovalResponse]):
    request: ApprovalRequestedEvent


class LiveApproval:
    def __init__(self, request: ApprovalRequestedEvent) -> None:
        self.human = request.human
        self.request_id = request.request_id
        self.call = request.call
        self.reason = request.reason
        loop = asyncio.get_running_loop()
        self._decision: asyncio.Future[ApprovalResponse | None] = loop.create_future()
        self._ack: asyncio.Future[Exception | None] = loop.create_future()

    async def answer(self, decision: ApprovalResponse) -> None:
        if not isinstance(decision, ApprovalResponse):
            raise DeclarationError("Approval answers must be an allow or deny response")
        if self.human and decision.remember:
            raise ConfigError("Human confirmation cannot be remembered")
        if self._decision.done():
            if self._decision.cancelled() or self._decision.result() is None:
                raise ApprovalUnavailable("This approval is no longer pending")
            if self._decision.result() != decision:
                raise ConfigError("An approval cannot change its submitted decision")
        else:
            self._decision.set_result(decision)
        failure = await asyncio.shield(self._ack)
        if failure is not None:
            raise failure

    async def decision(self) -> ApprovalResponse | None:
        return await self._decision

    def close(self, failure: Exception | None = None) -> None:
        if not self._decision.done():
            self._decision.set_result(None)
        if not self._ack.done():
            self._ack.set_result(failure)


class LiveApprovals:
    def __init__(self) -> None:
        self._items: dict[str, LiveApproval] = {}
        self._owned: dict[str, int] = {}
        self._responders: list[LiveResponder] = []

    def own(self, input_id: str) -> None:
        self._owned[input_id] = self._owned.get(input_id, 0) + 1

    def release(self, input_id: str) -> None:
        remaining = self._owned.pop(input_id, 0) - 1
        if remaining > 0:
            self._owned[input_id] = remaining

    def owns(self, input_id: str) -> bool:
        return input_id in self._owned

    def attach(self, responder: LiveResponder) -> None:
        self._responders.append(responder)

    def detach(self, responder: LiveResponder) -> None:
        self._responders.remove(responder)

    def successor(self, leaving: LiveResponder) -> LiveResponder | None:
        return next(
            (responder for responder in reversed(self._responders) if responder is not leaving),
            None,
        )

    def open(self, request: ApprovalRequestedEvent) -> LiveApproval:
        approval = LiveApproval(request)
        self._items[request.request_id] = approval
        return approval

    def get(self, request_id: str) -> LiveApproval | None:
        return self._items.get(request_id)

    def close(self, request_id: str, failure: Exception | None = None) -> None:
        approval = self._items.pop(request_id, None)
        if approval is not None:
            approval.close(failure)


class LiveResponder:
    def __init__(self, scope: Scope, log: SessionLog, live: LiveApprovals) -> None:
        self.scope = scope
        self.log = log
        self._live = live
        self.pending: dict[str, LiveApproval] = {}

    async def __aenter__(self) -> Self:
        self._remove_answer = self.scope.on(
            RequestApproval, self._answer, priority=Priority.OBSERVE
        )
        self._remove_human = self.scope.on(_HumanRequest, self._answer)
        self._remove_ack = self.scope.on(SessionAppended, self._ack)
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._remove_answer()
        await self._remove_human()
        await self._remove_ack()

    def adopt(self, request: LiveApproval) -> None:
        self.pending[request.request_id] = request

    def open_turn_input(self) -> str | None:
        turn = self.log.open_turn
        return turn.start.input_id if turn is not None else None

    def answers(self) -> bool:
        raise NotImplementedError

    def hand_over(self, message: str) -> None:
        successor = self._live.successor(self)
        for request in self.pending.values():
            if successor is not None:
                successor.adopt(request)
            else:
                self._live.close(request.request_id, ApprovalUnavailable(message))
        self.pending.clear()

    async def _answer(self, event: RequestApproval | _HumanRequest) -> ApprovalResponse | None:
        if not self.answers():
            return None
        request = self._live.open(event.request)
        self.pending[request.request_id] = request
        try:
            await self.log.publish(
                ApprovalNeededEvent(
                    request.request_id,
                    request.call,
                    request.reason,
                    human=request.human,
                    review=event.request.review,
                )
            )
            return await request.decision()
        except BaseException:
            self._live.close(
                request.request_id,
                ApprovalUnavailable("The approval wait ended before acknowledgement"),
            )
            raise

    def _ack(self, event: SessionAppended) -> None:
        if not isinstance(event.event, ApprovalResolvedEvent):
            return
        record = event.event
        request = self.pending.pop(record.request_id, None)
        if request is not None:
            self._live.close(
                request.request_id,
                None
                if record.status == ApprovalStatus.ANSWERED
                else ApprovalUnavailable(record.reason or "The approval was interrupted"),
            )


class _Route:
    def __init__(
        self, parent: Approver | None, reviewer: ApprovalReviewer | None, approver: Approver | None
    ) -> None:
        self.parent = parent
        self.reviewer = reviewer
        self.approver = approver
        self.review: ReviewOutcome | None = None

    def handoff(self, request: ApprovalRequestedEvent) -> ApprovalRequestedEvent:
        if self.review is None:
            return request
        return replace(
            request,
            review=self.review,
            human=self.requires_human(request),
        )

    def requires_human(self, request: ApprovalRequestedEvent) -> bool:
        return request.human or (self.review is not None and self.review.decision is Decision.HUMAN)

    def report(self, outcome: ReviewOutcome) -> None:
        self.review = outcome


class SessionResponder(LiveResponder):
    async def __aenter__(self) -> Self:
        await super().__aenter__()
        self._live.attach(self)
        return self

    async def __aexit__(self, *exc: object) -> None:
        self._live.detach(self)
        await super().__aexit__(*exc)
        self.hand_over("The session approval responder was closed")

    def answers(self) -> bool:
        input_id = self.open_turn_input()
        return input_id is None or not self._live.owns(input_id)


class SessionApprovals:
    def __init__(
        self,
        scope: Scope,
        log: SessionLog,
        control: SessionControl,
        live: LiveApprovals,
    ) -> None:
        self.scope = scope
        self.log = log
        self.control = control
        self._live = live

    @property
    def pending(self) -> tuple[PendingApproval, ...]:
        return self.log.approvals.pending_records

    @property
    def grants(self) -> tuple[ApprovalGrant, ...]:
        return self.log.approvals.grant_records

    def grant_for(self, tool: str, *, scope: str) -> ApprovalGrant | None:
        return next(
            (
                grant
                for grant in reversed(self.grants)
                if grant.tool == tool and grant.scope == scope
            ),
            None,
        )

    @asynccontextmanager
    async def responder(self) -> AsyncGenerator[None]:
        self.control.check_open()
        async with SessionResponder(self.scope, self.log, self._live):
            yield

    async def allow(self, request_id: str, *, remember: bool = False) -> None:
        await self._answer(request_id, ApprovalResponse(Decision.ALLOW, remember=remember))

    async def deny(self, request_id: str) -> None:
        await self._answer(request_id, ApprovalResponse(Decision.DENY))

    async def request(
        self,
        call: ToolCall,
        reason: str,
        *,
        scope: str = "tool-policy",
        identity: str | None = None,
        execution: ExecutionContext | None = None,
        human: bool = False,
        approver: Approver | None = None,
        timeout_seconds: float | None = None,
    ) -> Decision:
        response = await self.request_response(
            call,
            reason,
            scope=scope,
            identity=identity,
            execution=execution,
            approver=approver,
            human=human,
            timeout_seconds=timeout_seconds,
        )
        return response.decision

    async def request_response(
        self,
        call: ToolCall,
        reason: str,
        *,
        scope: str = "tool-policy",
        identity: str | None = None,
        execution: ExecutionContext | None = None,
        human: bool = False,
        approver: Approver | None = None,
        timeout_seconds: float | None = None,
    ) -> ApprovalResponse:
        self.control.check_open()
        if timeout_seconds is None:
            timeout_seconds = self.scope.get(ApprovalsConfig, DEFAULT_APPROVALS).timeout_seconds
        validate_approval_timeout(timeout_seconds)
        policy = self.scope.get(Approvals)
        route = self._route(policy, approver)
        grant = None
        if not human:
            identity = grant_identity(
                call, identity, execution, key=policy.grant_key if policy is not None else None
            )
            grant = self.log.approval_grant(identity, scope=scope)
        request = ApprovalRequestedEvent(
            uuid4().hex,
            call,
            reason,
            scope,
            grant.request_id if grant else None,
            identity,
            human=human,
            execution=execution,
        )
        await self.log.append(request)
        try:
            with review_scope(inherit=True):
                if grant is not None:
                    decision = ApprovalResponse(Decision.ALLOW, remember=True)
                else:
                    decision = await self._answer_request(
                        request, route, timeout_seconds=timeout_seconds
                    )
                await self.log.append(
                    ApprovalResolvedEvent(
                        request.request_id,
                        decision.decision,
                        remember=decision.remember,
                        source=decision.source,
                        reason=decision.reason,
                        review=decision.review,
                    )
                )
                validate_reviews()
                return decision
        except BaseException as exc:
            failure = (
                exc if isinstance(exc, Exception) else ApprovalUnavailable("Approval interrupted")
            )
            self._live.close(request.request_id, failure)
            record = self.log.approval(request.request_id)
            if record is not None and record.pending:
                await self.log.append(
                    ApprovalResolvedEvent(
                        request.request_id,
                        review=route.review,
                        status=ApprovalStatus.UNAVAILABLE
                        if isinstance(exc, ApprovalUnavailable)
                        else ApprovalStatus.INTERRUPTED,
                        reason=str(exc) if isinstance(exc, ApprovalUnavailable) else None,
                    )
                )
            raise

    async def revoke(self, request_id: str, *, reason: str = "revoked") -> None:
        self.control.check_open()
        record = self.log.approval(request_id)
        if record is None:
            raise NotFoundError(request_id)
        if not record.revoked:
            await self.log.append(ApprovalRevokedEvent(request_id, reason))

    async def _answer(self, request_id: str, decision: ApprovalResponse) -> None:
        self.control.check_open()
        self.log.check_persistence()
        pending = self._live.get(request_id)
        if pending is not None:
            await pending.answer(decision)
            return
        record = self.log.approval(request_id)
        if (
            record is not None
            and record.resolution is not None
            and record.resolution.status == ApprovalStatus.ANSWERED
        ):
            if (
                record.decision is not decision.decision
                or record.resolution.remember != decision.remember
            ):
                raise ConfigError("An approval cannot change its submitted decision")
            return
        latest = self.log.last(ApprovalResolvedEvent)
        if (
            latest is not None
            and latest.request_id == request_id
            and latest.status == ApprovalStatus.ANSWERED
        ):
            if latest.decision is not decision.decision or latest.remember != decision.remember:
                raise ConfigError("An approval cannot change its submitted decision")
            return
        if record is not None and (
            record.resolution is None or record.resolution.reason == _NO_RESPONDER
        ):
            raise ApprovalUnavailable(
                "No live responder held this approval; answer it from the stream that owns "
                "its turn or open session.approvals.responder() before it is requested"
            )
        raise ApprovalUnavailable("This approval is no longer pending")

    async def _answer_request(
        self,
        request: ApprovalRequestedEvent,
        route: _Route,
        *,
        timeout_seconds: float,
    ) -> ApprovalResponse:
        with span(
            "harnessed.approval_wait",
            scope=self.scope,
            session_id=self.log.id,
            tool=request.call.name,
            call_id=request.call.id,
        ) as current:
            decision = await self._wait(request, route, timeout_seconds=timeout_seconds)
            current.set_attribute("decision", decision.decision)
            return decision

    async def _wait(
        self,
        request: ApprovalRequestedEvent,
        route: _Route,
        *,
        timeout_seconds: float,
    ) -> ApprovalResponse:
        try:
            with suspend_tool_execution():
                async with asyncio.timeout(timeout_seconds):
                    decision = await self._respond(request, route)
            if decision is None:
                raise ApprovalUnavailable(_NO_RESPONDER)
            if isinstance(decision, Decision):
                decision = ApprovalResponse(decision)
            if not isinstance(decision, ApprovalResponse):
                raise DeclarationError("Approvers must return an allow or deny response")
            if route.requires_human(request) and (
                decision.remember or decision.source is not ApprovalSource.USER
            ):
                raise ApprovalUnavailable("Human confirmation requires a one-off user answer")
            if route.review is not None:
                return replace(decision, review=route.review)
            return decision
        except ApprovalUnavailable:
            raise
        except TimeoutError as exc:
            raise ApprovalUnavailable(
                f"Approval response timed out after {timeout_seconds:g} seconds"
            ) from exc
        except Exception as exc:
            logger.exception("Approval responder failed for %s", request.call.name)
            raise ApprovalUnavailable(f"Approval responder failed: {type(exc).__name__}") from exc

    def _route(self, policy: Approvals | None, approver: Approver | None) -> _Route:
        reviewer = policy.reviewer if policy is not None else None
        if approver is None and policy is not None:
            approver = policy.approver
        return _Route(
            self.scope.get(PARENT_APPROVER),
            reviewer if reviewer is not None else self.scope.get(ApprovalReviewer),
            approver if approver is not None else self.scope.get(Approver),
        )

    async def _respond(
        self, request: ApprovalRequestedEvent, route: _Route
    ) -> ApprovalResponse | Decision | None:
        if route.parent is not None:
            return await route.parent.ask(request)
        if not request.human and route.reviewer is not None:
            instructions = self.log.review_instructions()
            review = ApprovalReviewRequest(
                request, self.log.history_entries(), instructions, report=route.report
            )
            answer = await route.reviewer.review(review)
            if answer is not None:
                if not isinstance(answer, ApprovalResponse):
                    raise DeclarationError("Reviewers must return an ApprovalResponse or None")
                if answer.decision is Decision.ALLOW:
                    validity = ReviewValidity(instructions, self.log.review_instructions)
                    validity.retain()
                return replace(answer, source=ApprovalSource.REVIEWER)
        request = route.handoff(request)
        if route.approver is not None:
            return await route.approver.ask(request)
        if request.human:
            return await self.scope.dispatch(_HumanRequest(request))
        return await self.scope.dispatch(RequestApproval(request, self.scope[SessionContext]))
