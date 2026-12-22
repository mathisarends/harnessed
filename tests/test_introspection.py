import json
from collections.abc import Mapping

import pytest
from pydantic import TypeAdapter, ValidationError

from harnessed import (
    Agent,
    ApprovalRules,
    Approvals,
    Inject,
    Plugin,
    PluginScope,
    Service,
    hook,
    observes,
    tool,
)
from harnessed.hooks import SessionClosing
from harnessed.models import ToolDefinition, ToolResult, ToolStatus
from harnessed.plugins import Introspection, Shell
from harnessed.plugins.introspection import (
    AvailableTool,
    BoundService,
    DisabledTool,
    MissingToolServices,
    PluginDetails,
    PluginList,
    ServiceKind,
    ServiceList,
    ToolReport,
    UnboundService,
    UnknownAvailability,
    UnknownMount,
    UnregisteredTool,
)
from harnessed.shell import ShellBackend
from harnessed.testing import ScriptedModel, call
from harnessed.tools import ToolContext, ToolRegistry

_TOOLS = {"list_plugins", "inspect_plugin", "list_services", "explain_tool"}


async def test_scripted_diagnostics_follow_runtime_backend_without_running_commands():
    starts = []
    calls = []

    class Backend(Plugin, provides=ShellBackend):
        async def setup(self, scope: PluginScope) -> None:
            starts.append("provider")
            self.token = "sentinel secret"

        async def run(self, argv, *, cwd, timeout_seconds):
            calls.append(argv)
            raise AssertionError("unexpected execution")

    query = call("explain_tool", name="run_command")
    model = ScriptedModel(
        [
            query,
            "waiting",
            query,
            call("explain_tool", name="start_command"),
            call("list_services"),
            "ready",
        ]
    )
    agent = Agent(model=model, plugins=[Introspection()])
    async with agent.session() as session:
        shell = await session.mount(Shell())
        definitions = {name: session.tools[name] for name in _TOOLS}
        registry = session.scope[ToolRegistry]
        assert all(registry.is_readonly(name) for name in _TOOLS)
        first = await session.run("Why can't I run commands?")
        waiting = json.loads(first.tool_calls[0][1].text)
        assert waiting["availability"] == "not_registered"
        assert "cause" not in waiting
        reports = TypeAdapter(ToolReport)
        assert isinstance(reports.validate_json(first.tool_calls[0][1].text), UnregisteredTool)
        (candidate,) = waiting["candidates"]
        assert candidate["mount_id"] == shell.mount_id
        assert candidate["missing"] == ["ShellBackend"]
        assert candidate["status"] == "waiting"
        assert starts == []

        backend = await session.mount(Backend())
        second = await session.run("Check again")
        available, disabled, services = [json.loads(result.text) for _, result in second.tool_calls]
        assert available == {
            "name": "run_command",
            "availability": "available",
            "mount_id": shell.mount_id,
        }
        assert isinstance(reports.validate_json(second.tool_calls[0][1].text), AvailableTool)
        assert isinstance(reports.validate_json(second.tool_calls[1][1].text), DisabledTool)
        assert disabled["availability"] == "disabled"
        assert disabled["cause"] == "condition"
        assert any(
            item["key"] == "ShellBackend" and item["mount_id"] == backend.mount_id
            for item in services["services"]
        )
        assert definitions == {name: session.tools[name] for name in _TOOLS}
        assert "sentinel secret" not in repr(model.requests)
        assert starts == ["provider"]
        assert calls == []


async def test_duplicate_names_stale_mounts_and_unknown_causes():
    model = ScriptedModel([call("list_plugins"), "listed"])
    async with Agent(model=model, plugins=[Introspection()]).session() as session:
        recipe = Plugin(name="Same")
        first = await session.mount(recipe)
        second = await session.mount(recipe)
        result = await session.run("Which plugins?")
        listing = json.loads(result.tool_calls[0][1].text)
        matches = [item["mount_id"] for item in listing["plugins"] if item["name"] == "Same"]
        assert matches == [first.mount_id, second.mount_id]
        await first.aclose()
        model.responses.extend(
            [
                call("inspect_plugin", mount_id=matches[0]),
                call("inspect_plugin", mount_id=matches[1]),
                call("explain_tool", name="gone"),
                "done",
            ]
        )
        result = await session.run("Check both")
        stale, live, unknown = [json.loads(item.text) for _, item in result.tool_calls]
        assert stale == {"error": "unknown_mount"}
        assert live["mount_id"] == second.mount_id and live["status"] == "active"
        assert unknown["cause"] == "unknown" and unknown["candidates"] == []


async def test_failed_setup_exposes_only_candidate_status_and_service_metadata():
    class Broken(Plugin, needs=(int,), provides=ShellBackend):
        async def setup(self, scope: PluginScope) -> None:
            raise RuntimeError("sentinel secret")

    model = ScriptedModel([])
    async with Agent(model=model, plugins=[Introspection()]).session() as session:
        shell = await session.mount(Shell())
        provider = await session.mount(Broken())
        session.scope.provide(int, 1)
        with pytest.raises(ExceptionGroup, match="Plugin composition failed"):
            await session.scope.settle()
        model.responses.extend(
            [
                call("inspect_plugin", mount_id=shell.mount_id),
                call("inspect_plugin", mount_id=provider.mount_id),
                "done",
            ]
        )
        result = await session.run("Find the failed service")
        consumer, failed = [json.loads(item.text) for _, item in result.tool_calls]
        backend = next(item for item in consumer["needs"] if item["key"] == "ShellBackend")
        assert backend["candidates"] == [provider.mount_id]
        assert "run_command" in consumer["declared_tools"]
        assert consumer["registered_tools"] == []
        assert failed["status"] == "failed"
        assert failed["provides"] == ["ShellBackend"] and failed["published"] == []
        assert "sentinel secret" not in repr(model.requests)


async def test_inspection_bounds_metadata_and_omits_configuration_and_service_values():
    class Example(Plugin):
        optional = observes(float)

        @hook(SessionClosing)
        async def closed(self, event: SessionClosing) -> None:
            pass

        @tool(description="sentinel secret")
        def example(self) -> None:
            pytest.fail("inspection invoked the target")

    model = ScriptedModel([])
    async with Agent(model=model, plugins=[Introspection()]).session() as session:
        mount = await session.mount(Example(name="X" * 10000))
        await session.mount(Service(str, "sentinel secret"))
        for _ in range(45):
            await session.mount(Plugin())
        model.responses.extend(
            [
                call("list_plugins"),
                call("inspect_plugin", mount_id=mount.mount_id),
                call("list_services"),
                call("explain_tool", name="example"),
                "done",
            ]
        )
        result = await session.run("Inspect")
        listing, details, services, tool_info = [json.loads(r.text) for _, r in result.tool_calls]
        assert listing["truncated"] and len(listing["plugins"]) == 40
        assert len(details["name"]) < 100
        assert details["observes"][0]["key"] == "float"
        assert details["observes"][0]["type"] == "unbound"
        assert details["hooks"] == ["SessionClosing"]
        assert details["registered_tools"] == ["example"]
        assert "str" in [item["key"] for item in services["services"]]
        assert tool_info["availability"] == "available"
        assert "sentinel secret" not in repr(result.tool_calls)


async def test_call_dependencies_and_availability_reader_failures_are_distinct():
    reads = []

    def reachable() -> bool:
        reads.append("reachable")
        raise RuntimeError("sentinel secret")

    async def choose(arguments: Mapping[str, object], context: ToolContext) -> ToolResult:
        pytest.fail("inspection invoked choose")

    class Lookup(Plugin):
        @tool
        def lookup(self, service: Inject[float]) -> None:
            pytest.fail("inspection invoked lookup")

    agent = Agent(model=ScriptedModel([]), plugins=[Introspection(), Lookup()])
    async with agent.session() as session:
        definition = ToolDefinition("choose", "", {"type": "object"})
        session.scope[ToolRegistry].register_external(
            definition, choose, owner=session.scope, reachable=reachable
        )
        inspector = session.plugin(Introspection)
        details = await inspector.list_plugins()
        assert isinstance(details, PluginList) and details.plugins
        assert reads == []
        missing = await inspector.explain_tool("lookup")
        assert isinstance(missing, MissingToolServices)
        assert missing.missing == ("float",)
        assert reads == []
        unknown = await inspector.explain_tool("choose")
        assert isinstance(unknown, UnknownAvailability)
        assert unknown.model_dump(mode="json") == {"availability": "unknown", "cause": "unknown"}
        assert reads == ["reachable"]


async def test_typed_details_separate_unbound_services_and_reject_unexpected_fields():
    async with Agent(model=ScriptedModel([]), plugins=[Introspection()]).session() as session:
        inspector = session.plugin(Introspection)
        shell = await session.mount(Shell())
        waiting = await inspector.inspect_plugin(shell.mount_id)
        assert isinstance(waiting, PluginDetails)
        backend = next(item for item in waiting.needs if item.key == "ShellBackend")
        assert isinstance(backend, UnboundService)
        assert "provider" not in backend.model_dump()
        with pytest.raises(ValidationError, match="extra_forbidden"):
            PluginDetails.model_validate({**waiting.model_dump(), "config": "private"})
        with pytest.raises(ValidationError, match="frozen_instance"):
            waiting.name = "changed"

        services = await inspector.list_services()
        assert isinstance(services, ServiceList)
        registry = next(item for item in services.services if item.key == "ToolRegistry")
        assert isinstance(registry, BoundService) and registry.type is ServiceKind.BOUND
        await shell.aclose()
        stale = await inspector.inspect_plugin(shell.mount_id)
        assert isinstance(stale, UnknownMount)


async def test_introspection_is_opt_in_and_subject_to_approvals():
    model = ScriptedModel([call("list_plugins"), "denied"])
    async with Agent(model=model).session() as session:
        assert _TOOLS.isdisjoint(session.tools)
        assert session.inspection.snapshot().mounts
    policy = Approvals(rules=ApprovalRules(deny=[Introspection.list_plugins]))
    agent = Agent(model=model, plugins=[Introspection()], approvals=policy)
    result = await agent.run("Inspect")
    assert result.tool_calls[0][1].status is ToolStatus.DENIED
