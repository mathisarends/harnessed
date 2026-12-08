from typing import Annotated

import pytest

from harnessed import Agent, Plugin, PluginValidation, Service, ToolContext, observes, tool
from harnessed.errors import PluginDependencyWarning
from harnessed.kernel import Inject, InjectMarker, Key, PluginScope
from harnessed.testing import ScriptedModel
from harnessed.tools import SessionTools, ToolAvailability
from tests._skills import SKILL_TOOLS, own_tools


class Switch:
    def __init__(self, *, on: bool = True) -> None:
        self.on = on


class Work(Plugin, needs=(Switch,)):
    def available(self, state: Inject[Switch]) -> bool:
        return state.on

    @tool(when=available, readonly=True, description="Original work")
    def work(self) -> str:
        return "done"


class Replacement(Plugin):
    @tool(name="work", override=True, readonly=True, description="Replacement work")
    def work(self) -> str:
        return "replacement"


async def test_session_tools_reflect_visibility_activation_conditions_and_replacement():
    model = ScriptedModel(["done"])
    agent = Agent(model=model, plugins=[Work()], plugin_validation=PluginValidation.WARN)
    with pytest.warns(PluginDependencyWarning, match="Work requires Switch"):
        async with agent.session() as session:
            view = session.tools
            assert isinstance(view, SessionTools) and session.tools is view
            assert view.names == SKILL_TOOLS and len(view) == len(SKILL_TOOLS)
            assert "work" not in view
            assert view.explain("work").availability is ToolAvailability.NOT_REGISTERED
            with pytest.raises(KeyError, match="work"):
                view["work"]
            switch = Switch()
            service = await session.mount(Service(Switch, switch))
            definition = view["work"]
            assert view.names == SKILL_TOOLS | {"work"} and len(view) == len(SKILL_TOOLS) + 1
            assert list(view)[-1] == "work" and list(view.values())[-1] == definition
            assert list(view.items())[-1] == ("work", definition)
            await session.run("Inspect")
            assert model.requests[0].tools == tuple(view.values())
            with pytest.raises(TypeError):
                view["work"] = definition
            replacement = await session.mount(Replacement())
            assert view["work"].description == "Replacement work"
            assert view.explain(Work.work).availability is ToolAvailability.NOT_REGISTERED
            assert view.explain(Replacement.work) == view.explain("work")
            await replacement.aclose()
            assert view.explain(Work.work) == view.explain("work")
            switch.on = False
            assert view["work"] == definition
            switch.on = True
            off = session.scope.provide(Switch, Switch(on=False))
            await session.scope.settle()
            assert view.explain("work").availability is ToolAvailability.DISABLED
            assert "work" not in view and view.names == SKILL_TOOLS
            with pytest.raises(KeyError):
                view["work"]
            await off()
            await session.scope.settle()
            assert view["work"] == definition
            await service.aclose()
            assert view.names == SKILL_TOOLS


async def test_tool_explanation_tracks_call_services_without_restarting_plugin():
    starts = []

    class Dynamic(Plugin):
        switch = observes(Switch)

        async def setup(self, scope: PluginScope) -> None:
            starts.append(self)

        def allowed(self) -> bool:
            return self.switch is not None and self.switch.on

        @tool(when=allowed)
        def work(
            self,
            text: str,
            service: Inject[int],
            *,
            ctx: Inject[ToolContext],
            optional: Inject[float | None],
        ) -> str:
            return text

    model = ScriptedModel(["before", "after"])
    async with Agent(model=model, plugins=[Dynamic()]).session() as session:
        snapshot = session.tools.explain(Dynamic.work)
        assert snapshot.availability is ToolAvailability.MISSING_SERVICES
        assert snapshot.missing_services == (int,)
        assert snapshot.definition is not None
        assert list(snapshot.definition.parameters["properties"]) == ["text"]
        await session.run("before")
        assert own_tools(model.requests[0].tools) == ()
        async with session.mount(Service(int, 1)):
            assert session.tools.explain("work").availability is ToolAvailability.DISABLED
            assert len(starts) == 1
            async with session.mount(Service(Switch, Switch())):
                assert session.tools.explain("work").availability is ToolAvailability.AVAILABLE
                await session.run("after")
                assert model.requests[1].tools == tuple(session.tools.values())
            await session.scope.settle()
            assert session.tools.explain("work").availability is ToolAvailability.DISABLED
            assert len(starts) == 3
        assert session.tools.explain("work").missing_services == (int,)
        assert snapshot.missing_services == (int,)
        assert session.tools.explain("unknown").availability is ToolAvailability.NOT_REGISTERED


async def test_named_predicate_requirements_and_disabled_overrides_are_explained():
    gate = Key[bool]("application.gate")

    def allowed(value: Annotated[bool, InjectMarker(gate)]) -> bool:
        return value

    class Named(Plugin):
        @tool(name="work", when=allowed, override=True)
        def unavailable(self) -> str:
            return "disabled"

    async with Agent(model=ScriptedModel([]), plugins=[Replacement()]).session() as session:
        async with session.mount(Named()):
            missing = session.tools.explain("work")
            assert missing.availability is ToolAvailability.DISABLED
            assert missing.missing_services == ()
            assert "work" not in session.tools
        async with session.mount(Service(gate, True)), session.mount(Named()):
            assert session.tools.explain("work").availability is ToolAvailability.AVAILABLE
        assert session.tools.explain("work").availability is ToolAvailability.AVAILABLE


async def test_predicate_failures_fail_the_activation():
    def broken() -> bool:
        raise ValueError("predicate failed")

    class Invalid(Plugin):
        @tool(when=broken)
        def work(self) -> str:
            return "unused"

    async with Agent(model=ScriptedModel([])).session() as session:
        with pytest.raises(ValueError, match="predicate failed"):
            await session.mount(Invalid())
        assert session.tools.explain("work").availability is ToolAvailability.NOT_REGISTERED
