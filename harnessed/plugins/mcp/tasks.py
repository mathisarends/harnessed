import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import override

from fastmcp.utilities.tasks import TASKS_EXTENSION_ID
from fastmcp_tasks.client_models import (
    CancelTaskRequest,
    ClientCreateTaskResult,
    ClientGetTaskResult,
    GetTaskRequest,
    GetTaskRequestParams,
    UpdateTaskRequest,
    UpdateTaskRequestParams,
)
from mcp import ClientSession
from mcp.client import ClaimContext, ClientExtension, ResultClaim
from mcp.client.session import ClientRequestContext
from mcp.types import CallToolResult, ErrorData, InputRequest, Result, TextContent
from pydantic import TypeAdapter

from harnessed.tools import ToolContext, ToolError

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _ActiveCall:
    context: ToolContext
    deadline: asyncio.Timeout
    task_timeout_seconds: float


_ACTIVE_CALL = ContextVar[_ActiveCall]("mcp_active_call")
_CANCEL_TIMEOUT_SECONDS = 2.0
_DEFAULT_POLL_SECONDS = 0.5
_INPUT = TypeAdapter(InputRequest)


@asynccontextmanager
async def tool_deadline(
    context: ToolContext, *, call_timeout_seconds: float, task_timeout_seconds: float
) -> AsyncGenerator[None, None]:
    # The server decides whether a call is tasked only after receiving tools/call.
    async with asyncio.timeout(call_timeout_seconds) as deadline:
        token = _ACTIVE_CALL.set(_ActiveCall(context, deadline, task_timeout_seconds))
        try:
            yield
        finally:
            _ACTIVE_CALL.reset(token)


class TaskResults(ClientExtension):
    identifier = TASKS_EXTENSION_ID

    def __init__(self, max_input_rounds: int) -> None:
        self._max_input_rounds = max_input_rounds

    @override
    def claims(self) -> tuple[ResultClaim[ClientCreateTaskResult], ...]:
        return (ResultClaim(result_type="task", model=ClientCreateTaskResult, resolve=self._drive),)

    async def _drive(self, task: ClientCreateTaskResult, ctx: ClaimContext) -> CallToolResult:
        active = _ACTIVE_CALL.get()
        active.deadline.reschedule(asyncio.get_running_loop().time() + active.task_timeout_seconds)
        params = GetTaskRequestParams(task_id=task.task_id)
        try:
            return await self._poll(ctx.session, task, active.context)
        except (Exception, asyncio.CancelledError):
            # A timeout, protocol failure or interrupted callback can leave the task running.
            try:
                async with asyncio.timeout(_CANCEL_TIMEOUT_SECONDS):
                    await ctx.session.send_request(CancelTaskRequest(params=params), Result)
            except Exception:
                # The transport may already be gone. Preserve the original call outcome.
                logger.debug("Could not cancel MCP task %s", task.task_id, exc_info=True)
            raise

    async def _poll(
        self, session: ClientSession, task: ClientCreateTaskResult, context: ToolContext
    ) -> CallToolResult:
        params = GetTaskRequestParams(task_id=task.task_id)
        rounds = 0
        message = task.status_message
        if message:
            await context.progress(message)
        interval_ms = task.poll_interval_ms
        if task.status == "working" and interval_ms is not None and interval_ms > 0:
            await asyncio.sleep(interval_ms / 1000)
        while True:
            status = await session.send_request(GetTaskRequest(params=params), ClientGetTaskResult)
            if status.task_id != params.task_id:
                raise ToolError("MCP server returned the status of a different task")
            if status.status_message and status.status_message != message:
                message = status.status_message
                await context.progress(message)
            if status.status == "input_required":
                if rounds >= self._max_input_rounds:
                    raise ToolError("MCP task exceeded its input round limit")
                await _answer_task_input(session, status)
                rounds += 1
            elif status.status == "working":
                if status.poll_interval_ms is not None:
                    interval_ms = status.poll_interval_ms
                await asyncio.sleep(_poll_seconds(interval_ms))
            else:
                return _terminal_result(status)


def _poll_seconds(interval_ms: int | None) -> float:
    return (
        interval_ms / 1000 if interval_ms is not None and interval_ms > 0 else _DEFAULT_POLL_SECONDS
    )


async def _answer_task_input(session: ClientSession, status: ClientGetTaskResult) -> None:
    if not status.input_requests:
        raise ToolError("MCP task requested input without supplying a request")
    responses = {}
    for key, raw in status.input_requests.items():
        request = _INPUT.validate_python(raw)
        ctx = ClientRequestContext(session=session, request_id=key)
        response = await session.dispatch_input_request(ctx, request)
        if isinstance(response, ErrorData):
            raise ToolError(response.message)
        responses[key] = response.model_dump(by_alias=True, mode="json", exclude_none=True)
    params = UpdateTaskRequestParams(task_id=status.task_id, input_responses=responses)
    await session.send_request(UpdateTaskRequest(params=params), Result)


def _terminal_result(status: ClientGetTaskResult) -> CallToolResult:
    if status.status == "completed":
        return CallToolResult.model_validate(status.result)
    message = status.status_message or f"MCP task {status.status}"
    if status.error is not None and isinstance(detail := status.error.get("message"), str):
        message = detail
    return CallToolResult(content=[TextContent(type="text", text=message)], is_error=True)
