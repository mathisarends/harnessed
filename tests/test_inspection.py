import pytest

from harnessed import Agent, Host, Plugin, PluginScope, Service, needs, observes, tool
from harnessed.kernel import Key, PluginStatus, Scope
from harnessed.plugins import LocalWorkspace, Shell
from harnessed.sessions import SessionInspection
from harnessed.shell import ShellBackend
from harnessed.testing import ScriptedModel
from harnessed.tools import ToolAvailability, ToolDisabledReason, ToolRegistry


async def test_mount_identity_survives_reactivation_and_old_bindings_stay_frozen():
    starts = []

    class Consumer(Plugin, slot="consumer"):
        value = needs(str)
        optional = observes(int)

        async def setup(self, scope: PluginScope) -> None:
            starts.append(self.value)

    async with Scope() as scope:
        consumer = await scope.plugin(Consumer())
        waiting = scope.inspect_plugins()
        (initial,) = waiting.mounts
        assert initial.status is PluginStatus.WAITING
        assert initial.slot == "consumer"
        assert initial.missing == initial.needs
        assert initial.observes[0].binding is None
        assert starts == []

        recipe = Service(str, "sentinel secret")
        first = await scope.plugin(recipe)
        await scope.settle()
        original = scope.inspect_plugins()
        bound = original.mount(consumer.mount_id)
        assert bound.status is PluginStatus.ACTIVE
        assert bound.missing == ()
        assert bound.needs[0].binding.mount_id == first.mount_id
        assert bound.needs[0].binding == original.services[0]
        assert "sentinel secret" not in repr(original)
        assert starts == ["sentinel secret"]

        second = await scope.plugin(recipe)
        await scope.settle()
        replaced = scope.inspect_plugins()
        current = replaced.mount(consumer.mount_id)
        assert current.needs[0].binding.mount_id == second.mount_id != first.mount_id
        assert current.needs[0].binding.binding_id != bound.needs[0].binding.binding_id
        await second.aclose()
        await scope.settle()
        assert scope.inspect_plugins().services == original.services
        await first.aclose()
        await scope.settle()
        assert scope.inspect_plugins() == waiting
        assert original.mount(consumer.mount_id).needs[0].binding.mount_id == first.mount_id
        assert replaced.mount(second.mount_id).status is PluginStatus.ACTIVE
        assert len(starts) == 3


async def test_consumer_scope_controls_inheritance_shadowing_and_candidate_visibility():
    class Reader(Plugin, needs=(str,)):
        pass

    class Pending(Plugin, needs=(int,), provides=str):
        pass

    async with Scope() as root:
        left = root.extend()
        right = root.extend()
        a = await left.plugin(Reader())
        b = await right.plugin(Reader())
        pending = await left.plugin(Pending())
        state = root.inspect_plugins()
        assert state.mount(a.mount_id).missing[0].candidates == (pending.mount_id,)
        assert state.mount(b.mount_id).missing[0].candidates == ()

        inherited = await root.plugin(Service(str, "host"))
        local = await left.plugin(Service(str, "local"))
        await root.settle()
        state = root.inspect_plugins()
        local_binding = state.mount(a.mount_id).needs[0].binding
        host_binding = state.mount(b.mount_id).needs[0].binding
        assert local_binding.mount_id == local.mount_id and not local_binding.inherited
        assert host_binding.mount_id == inherited.mount_id and host_binding.inherited
        assert left.inspect_plugins().services == (local_binding,)
        assert right.inspect_plugins().services == (host_binding,)


async def test_missing_chain_uses_key_identity_and_stops_at_cycles():
    one = Key[str]("same")
    two = Key[str]("same")

    class First(Plugin, needs=(one,), provides=two):
        pass

    class Second(Plugin, needs=(two,), provides=one):
        pass

    async with Scope() as scope:
        first = await scope.plugin(First())
        second = await scope.plugin(Second())
        state = scope.inspect_plugins()
        assert state.mount(first.mount_id).missing[0].key is one
        assert state.dependencies(first.mount_id) == (state.mount(second.mount_id),)
        assert state.dependencies(second.mount_id) == (state.mount(first.mount_id),)


async def test_plugin_can_trace_shell_to_failed_provider_without_exception_payload():
    attempts = []

    class Broken(Plugin, needs=(int,), provides=ShellBackend):
        async def setup(self, scope: PluginScope) -> None:
            attempts.append("setup")
            raise RuntimeError("sentinel secret")

    class Observer(Plugin):
        inspection = needs(SessionInspection)

    async with Agent(model=ScriptedModel([]), plugins=[Observer()]).session() as session:
        shell = await session.mount(Shell())
        provider = await session.mount(Broken())
        (observer,) = session.scope.active_plugins(Observer)
        assert observer.inspection is session.inspection
        diagnostic = observer.inspection.explain_tool("run_command")
        assert diagnostic.availability is ToolAvailability.NOT_REGISTERED
        (candidate,) = diagnostic.candidates
        assert candidate.mount_id == shell.mount_id
        (backend,) = candidate.missing
        assert backend.key is ShellBackend
        assert backend.candidates == (provider.mount_id,)
        waiting = observer.inspection.snapshot()
        (upstream,) = waiting.dependencies(shell.mount_id)
        assert upstream.status is PluginStatus.WAITING
        assert upstream.missing[0].key is int
        assert attempts == []

        session.scope.provide(int, 1)
        with pytest.raises(ExceptionGroup, match="Plugin composition failed"):
            await session.scope.settle()
        failed = observer.inspection.snapshot()
        (cause,) = failed.dependencies(shell.mount_id)
        assert cause.status is PluginStatus.FAILED
        assert cause.published == ()
        assert "sentinel secret" not in repr(failed)
        assert waiting.mount(provider.mount_id).status is PluginStatus.WAITING
        assert attempts == ["setup"]


async def test_registry_owner_beats_declarations_including_overrides_and_dynamic_tools(tmp_path):
    class Override(Plugin):
        @tool(name="run_command", override=True)
        def replacement(self) -> None:
            pytest.fail("inspection called a tool")

    class Dynamic(Plugin):
        async def setup(self, scope: PluginScope) -> None:
            scope[ToolRegistry].register(self.action, name="dynamic", owner=scope)
            scope.provide(int, 1)

        def action(self) -> None:
            pytest.fail("inspection called a dynamic tool")

    async with Agent(model=ScriptedModel([])).session() as session:
        shell = await session.mount(Shell())
        workspace = await session.mount(LocalWorkspace(tmp_path))
        inspect = session.inspection
        assert inspect.explain_tool("run_command").mount_id == shell.mount_id
        disabled = inspect.explain_tool("start_command")
        assert disabled.disabled_reason is ToolDisabledReason.CONDITION
        assert disabled.mount_id == shell.mount_id
        state = inspect.snapshot()
        assert ShellBackend in state.mount(workspace.mount_id).provides
        async with session.mount(Override()) as override:
            assert inspect.explain_tool("run_command").mount_id == override.mount_id
            assert inspect.snapshot().tools.declared[override.mount_id] == ("run_command",)
        assert inspect.explain_tool("run_command").mount_id == shell.mount_id
        async with session.mount(Dynamic()) as dynamic:
            state = inspect.snapshot()
            assert state.tools.registered["dynamic"] == dynamic.mount_id
            assert state.mount(dynamic.mount_id).published == (int,)
            assert state.mount(dynamic.mount_id).provides == ()
        assert inspect.explain_tool("dynamic").candidates == ()
        assert inspect.snapshot().mount(dynamic.mount_id) is None


async def test_host_bindings_are_visible_without_exposing_other_sessions():
    class Client(Plugin, needs=(str,)):
        pass

    async with Host(Service(str, "host secret")) as host:
        runner = host.bind(Agent(model=ScriptedModel([])))
        async with runner.session() as first, runner.session() as second:
            client = await first.mount(Client())
            sibling = await second.mount(Plugin(name="private sibling"))
            state = first.inspection.snapshot()
            binding = state.mount(client.mount_id).needs[0].binding
            assert binding.inherited and binding.provider == "Service"
            assert state.mount(binding.mount_id) is None
            assert state.mount(sibling.mount_id) is None
            assert "host secret" not in repr(state)
            async with first.mount(Service(str, "local")) as local:
                local_state = first.inspection.snapshot()
                active = local_state.mount(client.mount_id).needs[0].binding
                assert not active.inherited and active.mount_id == local.mount_id
                assert binding in second.inspection.snapshot().services
