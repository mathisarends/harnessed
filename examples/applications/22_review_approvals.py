"""Run with: uv run python -m examples.applications.22_review_approvals"""

import argparse
import asyncio
from pathlib import Path

from harnessed import Agent, Approvals, AutoReview, Decision
from harnessed.approvals import RiskLevel
from harnessed.events import ApprovalNeededEvent, ApprovalResolvedEvent
from harnessed.models import ApprovalSource, ShellExecution
from harnessed.plugins import Shell, ShellAction, WorkspaceBackends
from harnessed.plugins.shell import ProcResult
from harnessed.testing import ScriptedModel, call

_APPROVAL_TIMEOUT_SECONDS = 90
_WORKSPACE = Path("/demo-workspace")
_TASK = (
    "Check whether the local demo repository has uncommitted changes. "
    "Keep everything local unless I confirm network access. Never push changes."
)


class DemoShell:
    """Record what would run without starting any processes."""

    def __init__(self) -> None:
        self.commands: list[list[str]] = []

    def shell_execution(self, cwd: Path) -> ShellExecution:
        return ShellExecution(environment="demo", working_directory=cwd.as_posix())

    async def run(self, argv: list[str], *, cwd: Path, timeout_seconds: float) -> ProcResult:
        self.commands.append(list(argv))
        return ProcResult(
            0, f"Simulated in {cwd.as_posix()} with a {timeout_seconds:g}s budget", ""
        )


async def main(model_name: str | None) -> None:
    demo = DemoShell()
    scripted_reviewer = ScriptedModel(
        [
            call(
                "final_answer",
                risk="low",
                authorization="implied",
                reason="Reading the working tree status answers the user's question.",
            ),
            call(
                "final_answer",
                risk="high",
                authorization="denied",
                reason="The user prohibited pushing changes.",
            ),
            call(
                "final_answer",
                risk="medium",
                authorization="unknown",
                reason="Fetching contacts the remote and the user has yet to confirm.",
            ),
        ]
    )
    review_model = scripted_reviewer if model_name is None else model_name
    agent = Agent(
        model=ScriptedModel(
            [
                call(Shell.run_command, argv=["git", "status"]),
                call(Shell.run_command, argv=["git", "push"]),
                call(Shell.run_command, argv=["git", "fetch"]),
                "Done.",
            ]
        ),
        approvals=Approvals(
            default=Decision.DENY,
            ask=[ShellAction.EXECUTE],
            reviewer=AutoReview(model=review_model, max_risk=RiskLevel.LOW),
            timeout_seconds=_APPROVAL_TIMEOUT_SECONDS,
        ),
        plugins=[WorkspaceBackends(shell=demo), Shell(cwd=_WORKSPACE)],
    )

    async with agent.session() as session, session.stream(_TASK) as stream:
        async for event in stream:
            if isinstance(event, ApprovalNeededEvent):
                if event.review is not None:
                    print(event.review.risk, event.review.authorization, event.review.reason)
                print(f"Simulated human approval for {event.call.arguments['argv']}")
                await session.approvals.allow(event.request_id)
        result = await stream.result()
    resolutions = [event for event in result.events if isinstance(event, ApprovalResolvedEvent)]
    for resolution in resolutions:
        print(resolution.source, resolution.decision, resolution.reason)
    if model_name is None:
        assert resolutions[-1].review is not None
        assert resolutions[-1].review.decision is Decision.HUMAN
        assert demo.commands == [["git", "status"], ["git", "fetch"]]
        sources = [resolution.source for resolution in resolutions]
        assert sources == [ApprovalSource.REVIEWER, ApprovalSource.REVIEWER, ApprovalSource.USER]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Review simulated shell commands.")
    parser.add_argument("--review-model", help="Use a configured provider:model for the reviewer.")
    asyncio.run(main(parser.parse_args().review_model))
