"""Run with: uv run python -m examples.applications.16_session_commits"""

import asyncio
import sqlite3
from contextlib import closing

from examples.applications._sqlite_sessions import SQLiteSessions
from harnessed import Agent
from harnessed.models import UserMessage
from harnessed.testing import ScriptedModel


async def main() -> None:
    with closing(sqlite3.connect(":memory:", check_same_thread=False)) as connection:
        store = SQLiteSessions(connection)
        agent = Agent(model=ScriptedModel(["Remembered.", "Continued."]))
        async with agent.session(id="support:4711", store=store) as session:
            await session.append_message(UserMessage("The customer is Ada."))
            first = await session.run("Remember the customer.")
            print(first.text)

        # The same id reopens the stored conversation, now or days later.
        async with agent.session(id="support:4711", store=store) as restored:
            assert restored.messages[0].text == "The customer is Ada."
            second = await restored.run("Continue our conversation.")
            print(second.text)

        async with agent.session(id="queued", store=store) as session:
            await session.pause()
            await session.submit("Wait for another request.")

        next_request = Agent(model=ScriptedModel(["Resumed."]))
        async with next_request.session(id="queued", store=store) as restored:
            await restored.resume()
            await restored.wait_until_idle()
            print(restored.messages[-1].text)


if __name__ == "__main__":
    asyncio.run(main())
