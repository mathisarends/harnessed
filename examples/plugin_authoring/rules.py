"""Run with: uv run python -m examples.plugin_authoring.rules (commands are simulated)."""

import asyncio

from harnessed import Agent, Plugin, hook, tool
from harnessed.events import ToolCallFinishedEvent
from harnessed.hooks import Next, ReviewToolResult
from harnessed.models import ModelChunk, ToolCall, ToolResult, ToolStatus, UserMessage, user
from harnessed.plugins import FileTools, Rules, when
from harnessed.testing import ScriptedModel


def is_pytest(call: ToolCall) -> bool:
    return "pytest" in call.command


class TestDiscipline(Plugin):
    def __init__(self) -> None:
        super().__init__()
        self.failures = 0

    @hook(ReviewToolResult)
    async def after_tests(self, event: ReviewToolResult, next_: Next[ToolResult]) -> ToolResult:
        result = await next_()
        if not is_pytest(event.call):
            return result
        if result.exit_code == 0:
            self.failures = 0
            return result
        self.failures += 1
        if self.failures == 1:
            return result.with_note("Read the first failure before editing anything.")
        if self.failures == 3:
            await event.session.append_message(
                UserMessage("Tests failed three times. Reconsider your approach.")
            )
        if self.failures >= 5:
            await event.session.inbox.steer(
                user("Stop editing. Summarize what you tried and what is wrong.")
            )
        return result


class SimulatedCommandsTools(Plugin):
    @tool(description="Run the simulated test command.")
    async def run_command(self, argv: list[str]) -> ToolResult:
        output = f"$ {' '.join(argv)}\nFAILED tests/test_auth.py::test_login"
        return ToolResult(output, ToolStatus.ERROR, exit_code=1)


commands = SimulatedCommandsTools()


async def main() -> None:
    await demo("class-plugin", TestDiscipline())
    await demo(
        "declarative-rules",
        Rules(
            [
                when(tool=SimulatedCommandsTools.run_command, command_contains="git push").steer(
                    "Never push directly. Open a PR instead."
                ),
                when(
                    tool=SimulatedCommandsTools.run_command,
                    exit_code=lambda code: code != 0,
                    repeated=3,
                ).context("Same command failed three times. Try something different."),
                when(
                    tool=SimulatedCommandsTools.run_command,
                    exit_code=lambda code: code != 0,
                    repeated=5,
                ).steer("Stop editing. Summarize what you tried."),
                when(tool=FileTools.read_file, result_tokens_over=20000).note(
                    "File is large. Use a line range next time."
                ),
            ],
            name="test-discipline-v1",
        ),
    )


async def demo(name: str, policy: Plugin) -> None:
    model = ScriptedModel(
        [
            *[
                [
                    ModelChunk(
                        tool_call=ToolCall("run_command", {"argv": ["python", "-m", "pytest"]})
                    )
                ]
                for _ in range(5)
            ],
            "I will summarize the attempts before editing again.",
        ]
    )
    agent = Agent(model=model, plugins=[commands, policy])
    print(f"\n{name}")
    async with agent.session() as session:
        async with session.stream("Run the tests and investigate failures.") as run_stream:
            async for event in run_stream:
                if isinstance(event, ToolCallFinishedEvent):
                    print(f"exit_code={event.result.exit_code}: {event.result.content}")
        prompts: list[str] = []
        for request in model.requests:
            prompts.extend(message.text for message in request.messages)
        assert any("three times" in text for text in prompts)
        steering = next(text for text in prompts if text.startswith("Stop editing"))
        print(f"steer: {steering}")


if __name__ == "__main__":
    asyncio.run(main())
