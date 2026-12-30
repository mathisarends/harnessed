"""Run with: uv run python -m examples.applications.approvals"""

import asyncio
from enum import StrEnum
from time import perf_counter

from harnessed import Agent, ApprovalRules, Approvals, Decision, Plugin, hook, tool
from harnessed.errors import ApprovalUnavailable
from harnessed.events import (
    ApprovalRequestedEvent,
    ApprovalResolvedEvent,
    ApprovalStatus,
    ToolCallFinishedEvent,
)
from harnessed.hooks import Denial, Next, RequestApproval, ToolPolicy
from harnessed.models import ApprovalResponse, ModelChunk, ToolCall, ToolStatus
from harnessed.testing import ScriptedModel, call

_POLICY_SECONDS = 0.005
_ANSWER_SECONDS = 0.025


class DocumentAction(StrEnum):
    PUBLISH = "publish"


async def main() -> None:
    await without_ui()
    await remembered_approval()
    await listener_and_priorities()
    await response_timeout()


async def without_ui() -> None:
    class HeadlessTools(Plugin):
        @tool(action=DocumentAction.PUBLISH)
        async def publish(self) -> str:
            raise AssertionError("Publishing requires approval")

    tools = HeadlessTools()

    model = ScriptedModel([[ModelChunk(tool_call=ToolCall("publish"))], "Approval unavailable."])
    async with Agent(
        model=model,
        approvals=Approvals(rules=ApprovalRules(ask=[DocumentAction.PUBLISH])),
        plugins=[tools],
    ).session() as session:
        result = await session.run("Publish the artifact.")
        returned = next(
            event for event in result.events if isinstance(event, ToolCallFinishedEvent)
        )
        assert returned.result.status == ToolStatus.UNAVAILABLE
        assert not session.approvals.pending
        print(f"No UI: {returned.result.status}; action was not executed.")


async def remembered_approval() -> None:
    asked = []

    class Publisher(Plugin):
        @tool(action=DocumentAction.PUBLISH)
        async def publish(self) -> str:
            return "Published."

    async def approve(request: ApprovalRequestedEvent) -> ApprovalResponse:
        asked.append(request.call.name)
        # remember=True allows matching calls for the rest of this session.
        return ApprovalResponse(Decision.ALLOW, remember=True)

    model = ScriptedModel([call("publish"), call("publish"), "Published twice."])
    agent = Agent(
        model=model,
        approvals=Approvals(rules=ApprovalRules(ask=[DocumentAction.PUBLISH]), approver=approve),
        plugins=[Publisher()],
    )
    result = await agent.run("Publish the artifact twice.")
    assert asked == ["publish"]
    print(f"Remembered approval: asked {len(asked)} time for 2 calls; {result.text}")


async def listener_and_priorities() -> None:
    order = []

    class ApprovedTools(Plugin):
        @tool(action=DocumentAction.PUBLISH)
        async def publish(self) -> str:
            order.append("execute")
            return "Artifact published by the offline example."

        @hook(ToolPolicy, priority=0)
        async def timing(
            self, _event: ToolPolicy, next_: Next[Decision | Denial]
        ) -> Decision | Denial:
            order.append("timer")
            start = perf_counter()
            result = await next_()
            print(f"Downstream policy time: {(perf_counter() - start) * 1000:.1f} ms")
            return result

        @hook(ToolPolicy, priority=100)
        async def check(
            self, _event: ToolPolicy, next_: Next[Decision | Denial]
        ) -> Decision | Denial:
            order.append("policy")
            await asyncio.sleep(_POLICY_SECONDS)
            return await next_()

        @hook(RequestApproval)
        async def answer(self, _event: RequestApproval) -> Decision:
            order.append("approval")
            start = perf_counter()
            await asyncio.sleep(_ANSWER_SECONDS)
            print(f"Approval response time: {(perf_counter() - start) * 1000:.1f} ms")
            return Decision.ALLOW

    model = ScriptedModel([[ModelChunk(tool_call=ToolCall("publish"))], "Published."])
    agent = Agent(
        model=model,
        approvals=Approvals(rules=ApprovalRules(ask=[DocumentAction.PUBLISH])),
        plugins=[ApprovedTools()],
    )

    async with agent.session() as session:
        await session.run("Publish the artifact.")
        assert order == ["timer", "policy", "approval", "execute"]
        print("Order:", " -> ".join(order))


async def response_timeout() -> None:
    never_answered = asyncio.Event()
    stopped = asyncio.Event()

    async def disconnected(_request: ApprovalRequestedEvent) -> None:
        try:
            await never_answered.wait()
        finally:
            stopped.set()

    async with Agent(
        model=ScriptedModel([]), approvals=Approvals(timeout_seconds=0.02, approver=disconnected)
    ).session() as session:
        try:
            await session.approvals.request(ToolCall("publish"), "Publish the artifact?")
        except ApprovalUnavailable as error:
            print(f"SDK: {error}")
        assert stopped.is_set() and (not session.approvals.pending)
        resolution = session.last(ApprovalResolvedEvent)
        assert resolution is not None and resolution.status is ApprovalStatus.UNAVAILABLE


if __name__ == "__main__":
    asyncio.run(main())
