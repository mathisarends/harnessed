import asyncio
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import override

import pytest

from harnessed import (
    Agent,
    AgentBinder,
    Approvals,
    Decision,
    Harness,
    Host,
    Plugin,
    PluginScope,
    PluginValidation,
    ReActLoop,
    Service,
    Session,
    SessionRunner,
    hook,
    needs,
)
from harnessed.children import ChildSessionRequest
from harnessed.errors import (
    HostClosed,
    PluginDependencyError,
    PluginDependencyWarning,
    SessionClosed,
)
from harnessed.hooks import SessionClosing, SessionOpened
from harnessed.models import ModelChunk
from harnessed.plugins import Subagents
from harnessed.testing import CallbackModel, ScriptedModel, call
from tests._coordination import release_on_exit


class Cache:
    pass


class Cached(Plugin):
    cache = needs(Cache)


class Unavailable:
    pass


class Incomplete(Plugin):
    required = needs(Unavailable)


async def test_two_hosts_bind_one_definition_and_keep_each_activation_local():
    primary, secondary, override = Cache(), Cache(), Cache()
    definition = Agent(model=ScriptedModel([]), plugins=[Cached()])
    async with (
        Host(Service(Cache, primary)) as first,
        Host(Service(Cache, secondary)) as second,
        first.bind(definition).session() as a,
        first.bind(definition).session() as b,
        second.bind(definition).session() as c,
    ):
        assert a.plugin(Cached) is not b.plugin(Cached)
        assert a.plugin(Cached).cache is b.plugin(Cached).cache is first[Cache] is primary
        assert c.plugin(Cached).cache is secondary
        local = Harness(ReActLoop(), ScriptedModel([]), Service(Cache, override), Cached())
        async with first.bind(local).session() as other:
            assert other.plugin(Cached).cache is override
            assert b.plugin(Cached).cache is primary
        assert first.get(Unavailable) is None
    with pytest.raises(PluginDependencyError, match="Cached requires Cache"):
        async with definition.session():
            pytest.fail("The definition acquired a host binding")


async def test_host_plugin_binds_a_worker_during_setup_and_observes_its_sessions():
    events = []
    worker = Harness(ReActLoop(), ScriptedModel(["done"]), Cached())

    class Workers(Plugin):
        binder = needs(AgentBinder)

        async def setup(self, scope: PluginScope) -> None:
            runner = self.binder.bind(worker)
            scope.provide(SessionRunner, runner)
            events.append("setup")

        @hook(SessionOpened)
        def opened(self, event: SessionOpened) -> None:
            events.append(("open", event.session.id))

        @hook(SessionClosing)
        def closing(self, event: SessionClosing) -> None:
            events.append(("close", event.session.id))

        async def teardown(self, scope: PluginScope) -> None:
            events.append("teardown")

    host = Host([Workers(), Service(Cache, Cache())])
    description = host.bind(worker).describe()
    assert any(Cache in plugin.provides for plugin in description.host)
    assert "needs: Cache (host)" in str(description)
    assert events == []
    async with host:
        runner = host[SessionRunner]
        result = await runner.run("work")
        assert result.text == "done"
        async with runner.session(id="next"):
            pass
    first_id = events[1][1]
    assert first_id and first_id != "next"
    assert events == [
        "setup",
        ("open", first_id),
        ("close", first_id),
        ("open", "next"),
        ("close", "next"),
        "teardown",
    ]


async def test_validation_is_local_to_each_session_and_host_startup_rolls_back():
    releases = []

    class Resource(Plugin):
        async def setup(self, scope: PluginScope) -> None:
            scope.effect(lambda: releases.append("released"))

    with pytest.raises(PluginDependencyError, match="Incomplete requires Unavailable"):
        async with Host(Resource(), Incomplete()):
            pytest.fail("Startup should have failed")
    assert releases == ["released"]

    permissive = Agent(
        model=ScriptedModel([]), plugins=[Incomplete()], plugin_validation=PluginValidation.WARN
    )
    strict = Agent(model=ScriptedModel(["ok"]))
    async with Host() as host, AsyncExitStack() as stack:
        with pytest.warns(PluginDependencyWarning, match="Incomplete"):
            await stack.enter_async_context(host.bind(permissive).session())
        result = await host.bind(strict).run("go")
        assert result.text == "ok"


async def test_shutdown_closes_sessions_before_shared_resources_and_stops_admission():
    events = []

    class Lifetime(Plugin):
        async def setup(self, scope: PluginScope) -> None:
            scope.effect(lambda: events.append("host"))

        @hook(SessionClosing)
        async def closing(self, event: SessionClosing) -> None:
            with pytest.raises(HostClosed):
                await runner.run("too late")
            events.append(event.session.id)

    host = Host(Lifetime())
    runner = host.bind(Agent(model=ScriptedModel([])))
    with pytest.raises(HostClosed):
        await runner.run("too early")
    async with AsyncExitStack() as sessions:
        async with host:
            first = await sessions.enter_async_context(runner.session(id="first"))
            await sessions.enter_async_context(runner.session(id="second"))
        assert events == ["second", "first", "host"]
        with pytest.raises(SessionClosed):
            await first.run("closed")
    with pytest.raises(HostClosed):
        host.get(Cache)
    assert events == ["second", "first", "host"]


async def test_shutdown_cancels_and_unwinds_a_session_still_opening():
    started = asyncio.Event()
    release = asyncio.Event()
    closed = []

    class Pending(Plugin):
        async def setup(self, scope: PluginScope) -> None:
            scope.effect(lambda: closed.append("session"))
            started.set()
            await release.wait()

    async with asyncio.timeout(5):
        async with Host() as host:
            runner = host.bind(Agent(model=ScriptedModel([]), plugins=[Pending()]))
            opening = asyncio.create_task(runner.run("work"))
            await started.wait()
        with pytest.raises(asyncio.CancelledError):
            await opening
    assert closed == ["session"]


async def test_cancelling_session_caller_during_host_shutdown_preserves_startup_rollback():
    started = asyncio.Event()
    rolling_back = asyncio.Event()
    release = asyncio.Event()
    closed = []

    class Pending(Plugin):
        async def setup(self, scope: PluginScope) -> None:
            async def close() -> None:
                rolling_back.set()
                await release.wait()
                closed.append("session")

            scope.effect(close)
            started.set()
            await asyncio.Event().wait()

    async with asyncio.timeout(5), AsyncExitStack() as stack:
        host = await stack.enter_async_context(Host())
        runner = host.bind(Agent(model=ScriptedModel([]), plugins=[Pending()]))
        opening = asyncio.create_task(runner.run("work"))
        await started.wait()
        shutdown = asyncio.create_task(stack.aclose())
        with release_on_exit(release):
            await rolling_back.wait()
            opening.cancel()
        with pytest.raises(asyncio.CancelledError):
            await opening
        await shutdown
    assert closed == ["session"]


async def test_cancelled_host_exit_finishes_turn_and_plugin_cleanup_in_order():
    running = asyncio.Event()
    stopping = asyncio.Event()
    release = asyncio.Event()
    events = []

    async def respond(request):
        try:
            running.set()
            await release.wait()
            yield ModelChunk(text="done")
        finally:
            events.append("model stopped")

    class Shared(Plugin):
        async def setup(self, scope: PluginScope) -> None:
            scope.effect(lambda: events.append("host closed"))

    class Conversation(Plugin):
        async def teardown(self, scope: PluginScope) -> None:
            stopping.set()
            await release.wait()
            events.append("session closed")

    async def application(sessions):
        async with Host(Shared()) as host:
            definition = Agent(model=CallbackModel(respond), plugins=[Conversation()])
            session = await sessions.enter_async_context(host.bind(definition).session())
            await session.submit("work")
            await running.wait()

    async with asyncio.timeout(5), AsyncExitStack() as sessions:
        app = asyncio.create_task(application(sessions))
        await stopping.wait()
        app.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await app
    assert events == ["model stopped", "session closed", "host closed"]


async def test_host_service_replacement_reactivates_only_inheriting_sessions():
    initial, replacement, local = Cache(), Cache(), Cache()

    class Publisher(Plugin):
        async def setup(self, scope: PluginScope) -> None:
            scope.provide(Cache, initial)
            scope.provide(Publisher, self)

        def publish(self, value: Cache) -> None:
            self.scope.provide(Cache, value)

    worker = Agent(model=ScriptedModel([]), plugins=[Cached()])
    overridden = Agent(model=ScriptedModel([]), plugins=[Service(Cache, local), Cached()])
    async with (
        Host(Publisher()) as host,
        host.bind(worker).session() as first,
        host.bind(overridden).session() as second,
    ):
        before = first.plugin(Cached)
        independent = second.plugin(Cached)
        assert before.cache is initial
        host[Publisher].publish(replacement)
        await first.scope.settle()
        await second.scope.settle()
        assert first.plugin(Cached) is not before
        assert first.plugin(Cached).cache is replacement
        assert second.plugin(Cached) is independent
        assert independent.cache is local


async def test_delegation_opens_an_isolated_child_on_the_same_host():
    worker = Agent(model=ScriptedModel(["child"]), plugins=[Cached()])
    delegation = call("delegate", agent="worker", task="work")
    parent = Agent(
        model=ScriptedModel([delegation, "parent"]),
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[Subagents({"worker": worker})],
    )
    async with Host(Service(Cache, Cache())) as host, host.bind(parent).session() as session:
        result = await session.run("delegate")
        assert result.text == "parent"
        assert session.children[0].text == "child"


async def test_hosted_delegation_preserves_a_custom_child_session_override():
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
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[Subagents({"worker": worker})],
    )
    async with Host() as host, host.bind(parent).session() as session:
        await session.run("delegate")
        assert session.children[0].text == "custom session"
