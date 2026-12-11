from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

import pytest

from harnessed import Agent, Approvals, Decision, Plugin, PluginConfig, Service, ToolContext, tool
from harnessed.events import ApprovalRequestedEvent, ToolCallFinishedEvent
from harnessed.kernel import Inject, InjectMarker, Key, PluginState, Scope
from harnessed.models import ApprovalResponse, ToolCall
from harnessed.testing import ScriptedModel, call, reply
from harnessed.tools import ToolAvailability, ToolRegistry, ToolSpec
from tests._skills import own_tools


@dataclass
class PointerState:
    has_snapshot: bool = False


def has_snapshot(*, state: Inject[PointerState]) -> bool:
    return state.has_snapshot


class PointerTools(Plugin, needs=(PointerState,)):
    @tool(when=has_snapshot)
    async def click_at(self, x: float, y: float) -> str:
        return f"clicked {x}, {y}"

    @tool(readonly=True)
    async def wait(self) -> str:
        return "waited"


async def test_disabled_tool_is_hidden_and_unavailable_without_asking_for_approval():
    def approve(request: ApprovalRequestedEvent) -> ApprovalResponse:
        pytest.fail("A disabled tool asked for approval")

    model = ScriptedModel([call(PointerTools.click_at, x=1.0, y=2.0), reply("done")])
    async with Agent(
        model=model,
        approvals=Approvals(default=Decision.ASK, approver=approve),
        plugins=[PointerTools(), Service(PointerState, PointerState())],
    ).session() as session:
        await session.run("click")
        assert [definition.name for definition in own_tools(model.requests[0].tools)] == ["wait"]
        result = session.last(ToolCallFinishedEvent).result
        assert result.status == "unavailable"
        assert "click_at" in result.text and "disabled" in result.text
        assert session.last(ApprovalRequestedEvent) is None
        assert session.tools.explain("click_at").availability is ToolAvailability.DISABLED


async def test_condition_holds_for_the_activation_and_keeps_the_tool_catalog_stable():
    state = PointerState()
    model = ScriptedModel([reply("first"), reply("second")])
    async with Agent(
        model=model, plugins=[PointerTools(), Service(PointerState, state)]
    ).session() as session:
        await session.run("click")
        state.has_snapshot = True
        await session.run("observed")
        assert own_tools(model.requests[0].tools) == own_tools(model.requests[1].tools)
        assert [definition.name for definition in own_tools(model.requests[1].tools)] == ["wait"]


async def test_a_dependency_restart_evaluates_the_condition_again():
    async with Agent(model=ScriptedModel([])).session() as session:
        await session.mount(Service(PointerState, PointerState()))
        await session.mount(PointerTools())
        registry = session.scope[ToolRegistry]
        planned = registry.plan(ToolCall("click_at", {"x": 1.0, "y": 2.0}))
        assert "click_at" not in session.tools
        replacement = session.scope.provide(PointerState, PointerState(has_snapshot=True))
        await session.scope.settle()
        click = session.tools["click_at"]
        assert set(click.parameters["properties"]) == {"x", "y"}
        rejected = registry.check_enabled(planned, scope=session.scope)
        assert rejected is not None and "registration changed" in rejected.text
        result = await registry.execute(ToolCall("click_at", {"x": 1.0, "y": 2.0}))
        assert result.text == "clicked 1.0, 2.0"
        await replacement()


class GatedConfig(PluginConfig):
    readonly: bool = False


class Gated(Plugin[GatedConfig], provides=True):
    checks = PluginState(lambda: 0)

    def _writable(self) -> bool:
        self.checks += 1
        return not self.config.readonly

    @tool(when=_writable)
    async def write(self) -> str:
        return "written"


class InheritedGated(Gated):
    pass


@pytest.mark.parametrize("readonly", [False, True])
async def test_private_method_conditions_bind_to_the_mounted_instance_once(readonly: bool):
    recipe = InheritedGated(config=GatedConfig(readonly=readonly))
    model = ScriptedModel([reply("first"), reply("second")])
    async with Agent(model=model, plugins=[recipe]).session() as session:
        await session.run("one")
        await session.run("two")
        registry = session.scope[ToolRegistry]
        result = await registry.execute(ToolCall("write"))
        assert result.status == ("unavailable" if readonly else "ok")
        assert [definition.name for definition in own_tools(model.requests[1].tools)] == (
            [] if readonly else ["write"]
        )
        assert session.scope[Gated].checks == 1


async def test_predicate_services_resolve_in_the_owning_scope_at_registration():
    async with Scope() as scope:
        registry = ToolRegistry(scope)

        @registry.tool(when=has_snapshot)
        async def missing() -> str:
            return "clicked"

        assert own_tools(registry.definitions) == ()
        assert (await registry.execute(ToolCall("missing"))).status == "unavailable"
        scope.provide(PointerState, PointerState(has_snapshot=True))
        assert own_tools(registry.definitions) == ()

        @registry.tool(when=has_snapshot)
        async def present() -> str:
            return "clicked"

        assert [definition.name for definition in own_tools(registry.definitions)] == ["present"]


async def test_optional_and_named_predicate_dependencies():
    snapshot = Key[PointerState]("snapshot")

    def can_click(state: Inject[PointerState | None]) -> bool:
        return state is None or state.has_snapshot

    def named_snapshot(state: Annotated[PointerState, InjectMarker(snapshot)]) -> bool:
        return state.has_snapshot

    async with Scope() as scope:
        registry = ToolRegistry(scope)
        registry.register(lambda: "optional", name="optional", when=can_click)
        scope.provide(snapshot, PointerState(has_snapshot=True))
        registry.register(lambda: "named", name="named", when=named_snapshot)
        assert [definition.name for definition in own_tools(registry.definitions)] == [
            "optional",
            "named",
        ]


async def test_disabled_override_never_falls_back_and_stale_plan_never_follows_replacement():
    async with Scope() as scope:
        registry = ToolRegistry(scope)

        @registry.tool
        async def click() -> str:
            return "original"

        original = registry.plan(ToolCall("click"))

        async def replacement() -> str:
            pytest.fail("A disabled replacement was executed")

        remove = registry.register(replacement, name="click", override=True, when=lambda: False)
        disabled = registry.plan(ToolCall("click"))
        assert own_tools(registry.definitions) == ()
        assert (await registry.execute(ToolCall("click"))).status == "unavailable"
        assert "registration changed" in registry.check_enabled(original, scope=scope).text
        await remove()
        assert "registration changed" in registry.check_enabled(disabled, scope=scope).text
        assert (await registry.execute(ToolCall("click"))).text == "original"


@pytest.mark.parametrize("when", [False, True, 0, "yes"])
def test_values_other_than_predicates_are_rejected(when: object):
    with pytest.raises(TypeError, match="synchronous predicate"):
        tool(when=when)(lambda: "clicked")
    with pytest.raises(TypeError, match="synchronous predicate"):
        ToolSpec(when=when)


def test_async_predicates_and_async_callable_objects_are_rejected():
    async def can_click() -> bool:
        return True

    with pytest.raises(TypeError, match="synchronous"):
        tool(when=can_click)(lambda: "clicked")

    class Predicate:
        async def __call__(self) -> bool:
            return True

    with pytest.raises(TypeError, match="synchronous"):
        ToolRegistry(Scope()).register(lambda: "clicked", when=Predicate())


def test_predicates_cannot_take_model_arguments_or_call_scoped_context():
    def by_argument(x: float) -> bool:
        return x > 0

    with pytest.raises(TypeError, match="parameters must use Inject"):
        ToolRegistry(Scope()).register(lambda: "clicked", when=by_argument)

    def by_call(call: Inject[ToolContext]) -> bool:
        return not call.cancelled

    with pytest.raises(TypeError, match="per-call ToolContext"):
        ToolRegistry(Scope()).register(lambda: "clicked", when=by_call)


@pytest.mark.parametrize("predicate", [lambda: 1, lambda: None])
async def test_non_boolean_predicate_results_fail_the_registration(
    predicate: Callable[[], object],
):
    async with Scope() as scope:
        registry = ToolRegistry(scope)
        with pytest.raises(TypeError, match="return a bool"):
            registry.register(lambda: "clicked", name="click", when=predicate)
        assert own_tools(registry.definitions) == ()


async def test_predicate_exceptions_fail_the_plugin_activation():
    def can_click() -> bool:
        raise RuntimeError("broken predicate")

    class Tools(Plugin):
        @tool(when=can_click)
        async def click(self) -> str:
            pytest.fail("A failed predicate allowed execution")

    with pytest.raises(RuntimeError, match="broken predicate"):
        async with Agent(model=ScriptedModel([]), plugins=[Tools()]).session():
            pass
