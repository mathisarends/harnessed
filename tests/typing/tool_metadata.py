from dataclasses import dataclass, replace
from typing import assert_type

from harnessed import Decision, FinalStepPolicy, Limits, Plugin, tool
from harnessed.hooks import (
    Denial,
    ExecuteTool,
    Next,
    PrepareRequest,
    PreStep,
    ReviewToolResult,
    ToolPolicy,
)
from harnessed.kernel import hook
from harnessed.models import ModelRequest, ToolRequirement, ToolRequirementMode, ToolResult
from harnessed.plugins import ShellAction, ToolSearch
from harnessed.tools import (
    ToolAnnotations,
    ToolChain,
    ToolIcon,
    ToolInfo,
    ToolMetadata,
    ToolPresentation,
    tool_name,
)


@dataclass(frozen=True)
class AuditTag:
    category: str


assert_type(ToolMetadata((AuditTag("workspace"),)).get(AuditTag), AuditTag | None)
Limits(max_steps=8, final_step=FinalStepPolicy.SUMMARIZE)


class Tools(Plugin):
    tool_search_description = "Switch between workspaces."

    @tool(
        presentation=ToolPresentation(
            title="Switch workspace",
            tags={"workspace"},
            icons=(ToolIcon("https://example.com/icon.png", theme="light"),),
            annotations=ToolAnnotations(idempotent_hint=True),
            meta={"category": "workspace"},
        ),
        metadata=(AuditTag("workspace"),),
        chain=ToolChain.STOP_AFTER,
    )
    async def switch(self) -> ToolResult:
        return ToolResult("new context", break_chain=True)

    @hook(ExecuteTool)
    async def execute(self, event: ExecuteTool, next_: Next[ToolResult]) -> ToolResult:
        assert_type(event.tool, ToolInfo | None)
        if event.tool is not None:
            assert_type(event.tool.metadata.get(AuditTag), AuditTag | None)
            assert_type(event.tool.presentation, ToolPresentation)
            assert_type(event.tool.presentation.title, str | None)
            assert_type(event.tool.presentation.tags, frozenset[str])
            assert_type(event.tool.presentation.icons, tuple[ToolIcon, ...])
            assert_type(event.tool.presentation.annotations, ToolAnnotations | None)
        return await next_()


ToolSearch(direct=[Tools.switch, ShellAction.EXECUTE])


def inspect_hooks(policy: ToolPolicy, review: ReviewToolResult, step: PreStep) -> None:
    assert_type(policy.tool, ToolInfo | None)
    assert_type(review.tool, ToolInfo | None)
    if step.budget is None:
        return
    assert_type(step.budget.max_steps, int)
    assert_type(step.budget.remaining_steps, int)
    assert_type(step.budget.is_last_step, bool)
    assert_type(step.budget.is_final_step, bool)


class Ordering(Plugin):
    @hook(ToolPolicy)
    async def order(self, event: ToolPolicy, next_: Next[Decision | Denial]) -> Decision | Denial:
        if event.matches(Tools.switch):
            return Denial("Switch the workspace only after reading it.")
        decision = await next_()
        assert_type(decision, Decision | Denial)
        return decision

    @hook(PrepareRequest)
    async def require(self, event: PrepareRequest, next_: Next[ModelRequest]) -> ModelRequest:
        request = await next_()
        assert_type(request.tool_requirement, ToolRequirement)
        assert_type(request.tool_requirement.mode, ToolRequirementMode)
        assert_type(request.tool_requirement.name, str | None)
        return replace(request, tool_requirement=ToolRequirement.tool(tool_name(Tools.switch)))
