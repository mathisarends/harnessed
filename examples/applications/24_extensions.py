"""Run with: uv run python -m examples.applications.24_extensions"""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from harnessed import Agent, Approvals, Decision
from harnessed.experimental import Extensions
from harnessed.models import Role
from harnessed.plugins import FilesystemTools, LocalWorkspace
from harnessed.testing import ScriptedModel, call

# What a model writes for itself: one ordinary plugin per file.
WORD_COUNT = '''from typing import override

from harnessed import Plugin, tool


class WordCount(Plugin):
    @override
    def instructions(self) -> str:
        return "Use word_count instead of counting words yourself."

    @tool(readonly=True)
    async def word_count(self, text: str) -> int:
        """Count the words in a text."""
        return len(text.split())
'''

# Its second attempt ignores punctuation that stands alone.
STRICTER = WORD_COUNT.replace(
    "len(text.split())", "sum(any(c.isalnum() for c in word) for word in text.split())"
)


async def main() -> None:
    with TemporaryDirectory(prefix="harnessed-extensions-") as directory:
        root = Path(directory)
        model = ScriptedModel(
            [
                call("write_file", path="extensions/counting.py", text=WORD_COUNT),
                call("load_extension", name="counting"),
                call("word_count", text="ship it - now"),
                call("write_file", path="extensions/counting.py", text=STRICTER),
                call("load_extension", name="counting"),
                call("word_count", text="ship it - now"),
                call("unload_extension", name="counting"),
                "The stricter version counts 3 words; I removed the extension again.",
            ]
        )
        agent = Agent(
            model=model,
            instructions="You are a careful assistant.",
            approvals=Approvals(default=Decision.ALLOW),
            plugins=[LocalWorkspace(root=root), FilesystemTools(), Extensions(root / "extensions")],
        )
        async with agent.session() as session:
            result = await session.run("Count the words in 'ship it - now'.")
            for step, request in enumerate(model.requests[1:], start=2):
                last = request.messages[-1]
                if last.role is Role.TOOL:
                    tools = "word_count" in [tool.name for tool in request.tools]
                    guided = "Use word_count" in request.messages[0].text
                    print(f"step {step}: word_count={tools} guided={guided} <- {last.text}")
            print(result.text)
            print("Tools afterwards:", sorted(session.tools))


if __name__ == "__main__":
    asyncio.run(main())
