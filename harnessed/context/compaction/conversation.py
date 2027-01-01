from dataclasses import replace
from typing import override

from harnessed.context.tokens import TokenCounter, count_request
from harnessed.errors import ContextLengthExceeded, ProviderError
from harnessed.models import (
    Model,
    ModelRequest,
    ModelResponse,
    ToolRequirement,
    ToolRequirementMode,
    UserMessage,
    sum_usage,
)
from harnessed.sessions.budgets import TokenLedger

from .summarizer import (
    CompactionPrompt,
    CompactionRequest,
    ModelSummarizer,
    Summary,
    SummaryError,
)

_LONGEST_HANDOFF_TOKENS = 10_000


class ConversationSummarizer(ModelSummarizer):
    def __init__(
        self,
        model: Model,
        conversation: ModelRequest,
        *,
        prompt: CompactionPrompt | None,
        counter: TokenCounter,
        budget: TokenLedger | None,
    ) -> None:
        super().__init__(model, prompt=prompt, counter=counter, batch_history=True, budget=budget)
        self._conversation = conversation

    @override
    async def summarize(self, request: CompactionRequest) -> Summary:
        prompt = await self._resolve_prompt(request.context)
        question = await self._question(prompt, request.max_summary_tokens)
        if question is not None:
            try:
                response = await self._ask(question)
            except ContextLengthExceeded:
                pass
            else:
                return self._completed(response)
        return await self._summarize_transcript(request, prompt)

    async def _question(self, prompt: str, summary_tokens: int) -> ModelRequest | None:
        conversation = self._conversation
        longest = min(summary_tokens, _LONGEST_HANDOFF_TOKENS)
        instruction = (
            f"{prompt}\n\nYour reply replaces the conversation above. Reply with the handoff only, "
            f"do not call tools and stay below {longest} tokens."
        )
        question = replace(
            conversation.append_message(UserMessage(instruction)),
            stable_messages=len(conversation.messages),
        )
        window = self.model.info.context_window
        if window is None:
            return question
        used = await count_request(self.counter, question)
        if used >= window:
            return None
        output_limit = question.settings.max_tokens
        if output_limit is None or output_limit <= window - used:
            return question
        settings = replace(question.settings, max_tokens=window - used)
        return replace(question, settings=settings)

    async def _ask(self, question: ModelRequest) -> ModelResponse:
        response = await self._request_summary(question)
        if (
            not response.message.tool_calls
            or question.tool_requirement.mode is ToolRequirementMode.NONE
        ):
            return response
        without_tools = replace(question, tool_requirement=ToolRequirement.no_tool())
        try:
            second = await self._request_summary(without_tools)
        except ProviderError as error:
            raise SummaryError(str(error), response.usage, model=self.model.info) from error
        return replace(second, usage=sum_usage((response.usage, second.usage)))
