from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import override

import pytest

from harnessed import Agent, Plugin, Service, Session, needs
from harnessed.children import ChildSessionRequest
from harnessed.errors import PluginDependencyError
from harnessed.plugins import Subagents
from harnessed.testing import ScriptedModel, call


class Cache:
    pass


class Cached(Plugin):
    cache = needs(Cache)


async def test_sessions_share_an_application_service_but_not_their_activations():
    cache = Cache()
    agent = Agent(model=ScriptedModel([]), plugins=[Service(Cache, cache), Cached()])
    async with agent.session() as first, agent.session() as second:
        assert first.plugin(Cached) is not second.plugin(Cached)
        assert first.plugin(Cached).cache is second.plugin(Cached).cache is cache


async def test_a_specialist_uses_only_the_services_its_own_agent_lists():
    cache = Cache()
    seen: list[Cache] = []

    class Recorder(Cached):
        async def setup(self, scope) -> None:
            seen.append(self.cache)

    def coordinator(specialist: Agent) -> Agent:
        return Agent(
            model=ScriptedModel([call("delegate", agent="worker", task="work"), "parent"]),
            plugins=[Service(Cache, cache), Subagents({"worker": specialist})],
        )

    shared = Agent(model=ScriptedModel(["child"]), plugins=[Service(Cache, cache), Recorder()])
    async with coordinator(shared).session() as session:
        await session.run("delegate")
        assert session.children[0].text == "child"
    assert seen == [cache]

    isolated = Agent(model=ScriptedModel(["unused"]), plugins=[Recorder()])
    with pytest.raises(PluginDependencyError, match="Recorder requires Cache"):
        async with isolated.session():
            pytest.fail("A specialist must list the services it needs")
    result = await coordinator(isolated).run("delegate")
    assert result.tool_calls[0][1].is_error
    assert seen == [cache]


async def test_delegation_uses_an_overridden_child_session():
    specialist = Agent(model=ScriptedModel(["custom session"]))

    class CustomWorker(Agent):
        @override
        @asynccontextmanager
        async def child_session(
            self, request: ChildSessionRequest
        ) -> AsyncGenerator[Session, None]:
            async with specialist.child_session(request) as session:
                yield session

    worker = CustomWorker(model=ScriptedModel(["default session"]))
    parent = Agent(
        model=ScriptedModel([call("delegate", agent="worker", task="work"), "parent"]),
        plugins=[Subagents({"worker": worker})],
    )
    async with parent.session() as session:
        await session.run("delegate")
        assert session.children[0].text == "custom session"
