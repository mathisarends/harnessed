from dataclasses import dataclass, replace

from harnessed.context import ApproximateTokenCounter, ContextBudget, TokenCounter, count_request
from harnessed.events import CompactionAppliedEvent, ModelRequestedEvent, PrefixChange
from harnessed.kernel import Scope
from harnessed.models import (
    Message,
    ModelInfo,
    ModelRequest,
    OutputMode,
    SystemMessage,
    ToolRequirement,
)
from harnessed.output.contracts import FINAL_ANSWER
from harnessed.sessions.budgets import TokenLedger, TokenReservation
from harnessed.sessions.log import SessionLog

_FINAL_STEP_INSTRUCTION = (
    "This is the final available step. End this turn with a text summary of the results, "
    "uncertainties and unfinished work based on the information already available. "
    "Do not call tools or claim unfinished work is complete."
)


@dataclass(frozen=True, slots=True)
class AdmittedRequest:
    request: ModelRequest
    reservation: TokenReservation
    token_summary: bool


async def admit_request(
    request: ModelRequest,
    model: ModelInfo,
    ledger: TokenLedger,
    *,
    scope: Scope,
    final_step: bool,
    token_summary: bool,
) -> AdmittedRequest | None:
    counter = scope.get(TokenCounter)
    if counter is None:
        counter = ApproximateTokenCounter()
    final = final_step or token_summary
    input_tokens = 0
    output = request.settings.max_tokens
    ceiling = None
    if ledger.estimate_input and ledger.snapshot is not None:
        input_tokens = await count_request(counter, request)
        ceiling = _generation_limit(scope, model, input_tokens)
    reservation = await ledger.reserve(input_tokens, output, final=final, ceiling=ceiling)
    if reservation is None and not final and ledger.may_summarize:
        request = summary_request(request, token_summary=True)
        input_tokens = await count_request(counter, request)
        ceiling = _generation_limit(scope, model, input_tokens)
        reservation = await ledger.reserve(input_tokens, output, final=True, ceiling=ceiling)
        token_summary = True
    if reservation is None:
        return None
    if reservation.max_output != request.settings.max_tokens:
        settings = replace(request.settings, max_tokens=reservation.max_output)
        request = replace(request, settings=settings)
    return AdmittedRequest(request, reservation, token_summary)


def summary_request(request: ModelRequest, *, token_summary: bool) -> ModelRequest:
    instruction = _FINAL_STEP_INSTRUCTION
    if token_summary:
        instruction = "Your remaining budget is reserved for the final response. " + instruction
    request = summary_policy(request)
    return request.append_message(SystemMessage(instruction))


def summary_policy(request: ModelRequest) -> ModelRequest:
    tools = request.tools
    if request.output_schema is not None and request.output_schema.mode is OutputMode.TOOL:
        tools = tuple(tool for tool in tools if tool.name != FINAL_ANSWER)
    return replace(
        request, tools=tools, output_schema=None, tool_requirement=ToolRequirement.no_tool()
    )


def opening_length(messages: tuple[Message, ...]) -> int:
    return next(
        (i for i, message in enumerate(messages) if not isinstance(message, SystemMessage)),
        len(messages),
    )


def prefix_change(log: SessionLog, request: ModelRequest, model: ModelInfo) -> PrefixChange | None:
    previous = log.last(ModelRequestedEvent)
    if previous is None:
        compacted = log.last(CompactionAppliedEvent) is not None
        return PrefixChange.COMPACTION if compacted else None
    if previous.model != model:
        return PrefixChange.MODEL
    earlier = previous.request
    if earlier.tools != request.tools:
        return PrefixChange.TOOLS
    if earlier.output_schema != request.output_schema:
        return PrefixChange.OUTPUT
    return _message_change(earlier.messages[: earlier.stable_messages], request.messages)


def _message_change(
    earlier: tuple[Message, ...], messages: tuple[Message, ...]
) -> PrefixChange | None:
    if messages[: len(earlier)] == earlier:
        return None
    if isinstance(earlier[0], SystemMessage) and messages[:1] != earlier[:1]:
        return PrefixChange.SYSTEM_PROMPT
    return PrefixChange.MESSAGES


def _generation_limit(scope: Scope, model: ModelInfo, input_tokens: int) -> int | None:
    context = scope.get(ContextBudget)
    window = model.context_window
    if context is not None:
        window = context.window_limit(window)
    if window is None:
        return model.max_output
    room = max(0, window - input_tokens)
    return room if model.max_output is None else min(model.max_output, room)
