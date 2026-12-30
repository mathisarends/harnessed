"""Run with: uv run python -m examples.applications.atomic_commits"""

import asyncio
import sqlite3
from contextlib import closing

from harnessed import Agent
from harnessed.models import UserMessage
from harnessed.testing import ScriptedModel

from .storage.repository import ConversationRepository, Speaker
from .storage.store import ConversationStore


async def main() -> None:
    with closing(sqlite3.connect(":memory:", check_same_thread=False)) as connection:
        repository = ConversationRepository(connection)
        store = ConversationStore(repository)
        model = ScriptedModel(["Remembered.", "Continued."])
        agent = Agent(model=model)
        async with agent.session(id="support:4711", store=store) as session:
            await session.run(UserMessage("Remember Ada.", id="customer-message"))
            messages = await repository.messages(session.id)
            assert [message.speaker for message in messages] == [Speaker.CUSTOMER, Speaker.AGENT]
            assert messages[0].key == "customer-message"
            assert messages[1].text == "Remembered."

        async with agent.session(id="support:4711", store=store) as session:
            await session.run("Continue.")
        messages = await repository.messages("support:4711")
        assert len(messages) == 4
        print("Domain messages and the session committed together.")


if __name__ == "__main__":
    asyncio.run(main())
