import asyncio
from collections import Counter

import pytest

from harnessed import Agent, Approvals, Decision, Plugin, SystemPrompt, tool
from harnessed.events import PluginValueChangedEvent, SystemMessageEvent
from harnessed.kernel import PluginScope, PluginStatus, needs
from harnessed.prompts import Instructions, PromptFormat
from harnessed.runtime.mounts import SessionMounts
from harnessed.testing import ScriptedModel, call
from tests._audit import Audit
from tests._skills import own_tools


class Feature(Plugin):
    def instructions(self) -> tuple[str | Instructions, ...]:
        return ("Runtime guidance.",)

    @tool
    async def inspect(self) -> str:
        return "Inspected."


@pytest.mark.parametrize("fail", [False, True])
async def test_use_owns_tools_and_guidance_through_normal_and_exceptional_exit(fail):
    async with Agent(model=ScriptedModel(["during", "after"])).session() as session:
        try:
            async with session.mount(Feature()) as mount:
                assert mount.instance is not None
                assert "inspect" in session.tools
                await session.run("during")
                if fail:
                    raise ValueError("leave the mount")
        except ValueError as error:
            assert fail and str(error) == "leave the mount"
        assert "inspect" not in session.tools
        await session.run("after")
        assert "The instructions from 'Feature' no longer apply." in [
            message.text for message in session.messages
        ]


async def test_unmounting_withdraws_instructions_and_keeps_the_system_prompt():
    model = ScriptedModel(["one", "two"])
    async with Agent(model=model, instructions="Fixed.").session() as session:
        session_audit = Audit(session)
        handle = await session.mount(Feature())
        assert not any(isinstance(e, PluginValueChangedEvent) for e in session_audit.events)
        assert await session.prompt.render() == "Fixed.\n\nRuntime guidance."
        await session.run("Use the capability")
        first = model.requests[-1]
        assert first.messages[0].text == "Fixed.\n\nRuntime guidance."
        assert all("Runtime guidance." not in m.text for m in first.messages[1:])
        assert [definition.name for definition in own_tools(first.tools)] == ["inspect"]
        await handle.aclose()
        assert session.state().plugin_values == {}
        await session.run("After unmount")
        assert [message.text for message in model.requests[-1].messages] == [
            "Fixed.\n\nRuntime guidance.",
            "Use the capability",
            "one",
            "The instructions from 'Feature' no longer apply.",
            "After unmount",
        ]
        assert own_tools(model.requests[-1].tools) == ()
        assert await session.prompt.render() == "Fixed."
        recorded = [e.content for e in session_audit.events if isinstance(e, SystemMessageEvent)]
        assert recorded == ["Fixed.\n\nRuntime guidance."]


@pytest.mark.parametrize(
    ("format", "expected"),
    [
        (PromptFormat.MARKDOWN, "## Role\n\nFixed.\n\n## Usage\n\nMounted."),
        (
            PromptFormat.XML,
            '<section title="Role">\nFixed.\n</section>\n\n'
            '<section title="Usage">\nMounted.\n</section>',
        ),
    ],
)
async def test_mounted_sections_use_the_session_prompt_format(format, expected):
    class Titled(Plugin):
        def instructions(self) -> Instructions:
            return Instructions(title="Usage", text="Mounted.")

    role = SystemPrompt(Instructions(title="Role", text="Fixed."), format=format)
    agent = Agent(model=ScriptedModel([]), instructions=role)
    async with agent.session() as session, session.mount(Titled()):
        assert await session.prompt.render() == expected


async def test_mounted_instructions_suspend_and_restart_with_the_plugin():
    class Backend:
        pass

    calls = []

    class Temporal(Plugin, needs=(Backend,)):
        def instructions(self) -> str:
            calls.append(self)
            return f"Activation {len(calls)}."

    model = ScriptedModel(["one", "two", "three"])
    async with Agent(model=model).session() as session:
        handle = await session.mount(Temporal())
        assert handle.status is PluginStatus.WAITING
        assert calls == [] and session.state().plugin_values == {}
        remove = session.scope.provide(Backend, Backend())
        await session.scope.settle()
        await session.run("Mounted")
        await remove()
        await session.scope.settle()
        assert session.state().plugin_values == {}
        await session.run("Suspended")
        assert "The instructions from 'Temporal' no longer apply." in [
            message.text for message in model.requests[-1].messages
        ]
        session.scope.provide(Backend, Backend())
        await session.scope.settle()
        await session.run("Restarted")
        assert any("Activation 2." in m.text for m in model.requests[-1].messages)
        assert len(calls) == 2


@pytest.mark.parametrize(
    "failure,error,expected_cleanup",
    [
        ("setup", ValueError, ["setup cleaned"]),
        ("provider", ValueError, ["setup cleaned", "teardown"]),
        ("factory", ValueError, ["setup cleaned", "factory cleaned", "teardown"]),
        ("file", FileNotFoundError, ["setup cleaned", "factory cleaned", "teardown"]),
        ("cancel", asyncio.CancelledError, ["setup cleaned", "factory cleaned", "teardown"]),
    ],
)
async def test_delivery_failures_roll_back_tools_context_and_owned_effects(
    failure, error, expected_cleanup, tmp_path
):
    effects = []

    async def factory(scope: PluginScope) -> str:
        scope.effect(lambda: effects.append("factory cleaned"))
        if failure == "cancel":
            raise asyncio.CancelledError
        if failure == "factory":
            raise ValueError("factory failed")
        return "Session rules."

    class Broken(Feature):
        async def setup(self, scope: PluginScope) -> None:
            scope.effect(lambda: effects.append("setup cleaned"))
            if failure == "setup":
                raise ValueError("setup failed")

        async def teardown(self, scope: PluginScope) -> None:
            effects.append("teardown")

        def instructions(self) -> tuple[str | Instructions, ...]:
            if failure == "provider":
                raise ValueError("provider failed")
            sections = (*super().instructions(), Instructions.from_factory(factory=factory))
            if failure == "file":
                sections += (Instructions.from_file(path=tmp_path / "missing.txt"),)
            return (*sections, "Configured rules.")

    model = ScriptedModel(["after failure"])
    async with Agent(model=model).session() as session:
        with pytest.raises(error):
            await session.mount(Broken())
        assert session.state().plugin_values == {}
        assert Counter(effects) == Counter(expected_cleanup)
        await session.run("No leaked capability")
        assert own_tools(model.requests[-1].tools) == ()
        assert all("rules." not in m.text for m in model.requests[-1].messages)
    assert Counter(effects) == Counter(expected_cleanup)


async def test_factory_runs_once_per_mount_activation_and_cleanup_belongs_to_mount():
    calls = []
    cleaned = []

    async def factory(scope: PluginScope) -> str:
        calls.append(scope)
        scope.effect(lambda: cleaned.append(scope))
        return "Factory guidance."

    class Factory(Plugin):
        def instructions(self) -> Instructions:
            return Instructions.from_factory(factory=factory)

    async with Agent(model=ScriptedModel(["one", "two"])).session() as session:
        handle = await session.mount(Factory())
        await session.run("First")
        await session.run("Second")
        assert len(calls) == 1 and cleaned == []
        await handle.aclose()
        assert cleaned == calls and session.state().plugin_values == {}


async def test_duplicate_plugin_names_have_independent_sections():
    class Guidance(Plugin):
        def instructions(self) -> str:
            return "Runtime guidance."

    model = ScriptedModel(["both", "one", "none"])
    async with Agent(model=model).session() as session:
        one = await session.mount(Guidance())
        two = await session.mount(Guidance())
        await session.run("Both")
        assert model.requests[-1].messages[0].text == "Runtime guidance.\n\nRuntime guidance."
        await one.aclose()
        await session.run("One")
        assert model.requests[-1].messages[-2].text == (
            "These instructions from 'Guidance' replace the earlier ones:\n\nRuntime guidance."
        )
        await two.aclose()
        await session.run("None")
        assert model.requests[-1].messages[-2].text == (
            "The instructions from 'Guidance' no longer apply."
        )


async def test_runtime_guidance_is_not_restored_as_a_durable_fact():
    model = ScriptedModel(["one", "two"])
    agent = Agent(model=model)
    async with agent.session() as session:
        await session.mount(Feature())
        await session.run("Mounted")
    async with agent.session() as restored:
        assert restored.state().plugin_values == {}
        await restored.run("Reopened")
        assert all("Runtime guidance." not in m.text for m in model.requests[-1].messages)


async def test_named_mounts_are_owned_by_the_session_and_reject_duplicates():
    mounted = []

    class Controller(Plugin):
        mounts = needs(SessionMounts)

        @tool
        async def extend(self) -> str:
            handle = await self.mounts.mount("feature", Feature())
            mounted.append(handle)
            with pytest.raises(ValueError, match="already mounted as 'feature'"):
                await self.mounts.mount("feature", Feature())
            return "Extended."

        @tool
        async def shrink(self) -> str:
            await self.mounts.unmount("feature")
            with pytest.raises(LookupError, match="No plugin is mounted as 'feature'"):
                await self.mounts.unmount("feature")
            return "Shrunk."

    model = ScriptedModel(
        [
            call("extend"),
            "extended",
            call("shrink"),
            "shrunk",
            call("extend"),
            "left mounted",
        ]
    )
    agent = Agent(model=model, plugins=[Controller()], approvals=Approvals(default=Decision.ALLOW))
    async with agent.session() as session:
        await session.run("Extend yourself")
        mounts = session.scope[SessionMounts]
        assert list(mounts) == ["feature"] and "feature" in mounts
        assert [definition.name for definition in own_tools(model.requests[1].tools)] == [
            "extend",
            "shrink",
            "inspect",
        ]
        assert model.requests[1].messages[-1].text == (
            "Instructions from 'Feature':\n\nRuntime guidance."
        )
        await session.run("Shrink again")
        assert "feature" not in mounts and "inspect" not in session.tools
        assert model.requests[-1].messages[-1].text == (
            "The instructions from 'Feature' no longer apply."
        )
        await session.run("Extend and leave it mounted")
        assert mounted[1].status is PluginStatus.ACTIVE
    assert [handle.status for handle in mounted] == [PluginStatus.DISPOSED] * 2
