"""Run with: uv run python -m examples.applications.23_resume_after_crash"""

import asyncio
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from examples.applications._sqlite_sessions import SQLiteSessions
from harnessed import Agent, ApprovalRules, Approvals, Plugin, tool
from harnessed.models import ToolMessage
from harnessed.testing import ScriptedModel, call


class Orders(Plugin):
    """Two tools whose process dies in the second one when ``crash`` is set."""

    def __init__(self, *, crash: bool) -> None:
        super().__init__()
        self.crash = crash

    @tool(readonly=True, description="Find the supplier with the best price.")
    async def find_supplier(self) -> str:
        return "Orchard Ltd."

    @tool(description="Place an order with the supplier.")
    async def place_order(self, item: str) -> str:
        if self.crash:
            os._exit(1)
        return f"Ordered {item}."


def _agent(model: ScriptedModel, *, crash: bool) -> Agent:
    return Agent(
        model=model,
        approvals=Approvals(rules=ApprovalRules(allow=[Orders.find_supplier, Orders.place_order])),
        plugins=[Orders(crash=crash)],
    )


async def _start_and_crash(database: str) -> None:
    with closing(sqlite3.connect(database, check_same_thread=False)) as connection:
        model = ScriptedModel([call("find_supplier"), call("place_order", item="apples")])
        agent = _agent(model, crash=True)
        async with agent.session(id="order:1", store=SQLiteSessions(connection)) as session:
            await session.run("Order apples from the cheapest supplier.")


async def _continue(database: str) -> None:
    with closing(sqlite3.connect(database, check_same_thread=False)) as connection:
        model = ScriptedModel(["I will check whether the order arrived."])
        agent = _agent(model, crash=False)
        async with agent.session(id="order:1", store=SQLiteSessions(connection)) as session:
            # The session waits: the application decides when the turn continues.
            print(f"Reopened: {session.status}")
            await session.resume()
            await session.wait_until_idle()
            found, ordered = [m for m in session.messages if isinstance(m, ToolMessage)]
            # The finished call is not repeated. The interrupted one may have
            # placed the order, so the model learns that its outcome is unknown.
            print(f"Kept: {found.text}")
            print(f"Reported: {ordered.text}")
            print(f"Answer: {session.messages[-1].text}")


async def main() -> None:
    if len(sys.argv) > 1:
        await _start_and_crash(sys.argv[1])
        return
    with TemporaryDirectory(prefix="harnessed-crash-") as directory:
        database = str(Path(directory) / "sessions.sqlite")
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "examples.applications.23_resume_after_crash", database
        )
        assert await process.wait() == 1
        await _continue(database)


if __name__ == "__main__":
    asyncio.run(main())
