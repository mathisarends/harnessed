"""Run offline with: uv run python -m examples.plugin_authoring.19_parameter_choices"""

import asyncio
from collections.abc import Mapping
from typing import Annotated

from pydantic import Field

from harnessed import Agent, Plugin, tool
from harnessed.testing import ScriptedModel, call
from harnessed.tools import ToolParameter


class Inbox(Plugin):
    """Unread messages that leave the inbox when they are archived."""

    def __init__(self, unread: dict[str, str]) -> None:
        super().__init__()
        self.unread = unread

    def archivable(self) -> Mapping[str, str]:
        """Each unread message by its ID, described by its subject."""
        return self.unread

    @tool
    def archive(
        self,
        message: Annotated[
            str, Field(description="The message to archive."), ToolParameter(choices=archivable)
        ],
    ) -> str:
        """Archive one unread message."""
        subject = self.unread.pop(message)
        return f"Archived {subject!r}."


def offered(model: ScriptedModel, request: int) -> str:
    """The message IDs one request let the model choose from."""
    archive = next((tool for tool in model.requests[request].tools if tool.name == "archive"), None)
    if archive is None:
        return "archive is not offered"
    options = archive.parameters["properties"]["message"]["anyOf"]
    return ", ".join(f"{option['const']} ({option['description']})" for option in options)


async def main() -> None:
    inbox = Inbox({"m1": "Invoice for March", "m2": "Team lunch on Friday"})
    model = ScriptedModel(
        [
            call(inbox.archive, message="m1"),
            # A value that was offered earlier is refused once it has left the choices.
            call(inbox.archive, message="m1"),
            call(inbox.archive, message="m2"),
            "Done.",
        ]
    )
    async with Agent(model=model, plugins=[inbox]).session() as session:
        result = await session.run("Archive every unread message")
        assert "archive" not in session.tools
    for step, (_call, message) in enumerate(result.tool_calls):
        print(f"Step {step + 1} offered: {offered(model, step)}")
        print(f"  {message.text}")
    print(f"Step 4 offered: {offered(model, 3)}")


if __name__ == "__main__":
    asyncio.run(main())
