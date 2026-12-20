from dataclasses import FrozenInstanceError

import pytest
from pydantic import ValidationError

from harnessed import Agent, Approvals, Decision, Plugin, hook, tool
from harnessed.hooks import ExecuteTool
from harnessed.models import ToolCall, ToolDefinition
from harnessed.testing import ScriptedModel, call
from harnessed.tools import (
    ToolAnnotations,
    ToolChain,
    ToolIcon,
    ToolInfo,
    ToolPresentation,
    ToolRegistry,
    ToolSpec,
)


async def test_decorator_captures_immutable_presentation_without_changing_model_or_permissions():
    tags = {"workspace"}
    meta = {"ui": {"labels": ["internal"]}}
    seen: list[ToolInfo] = []
    annotations = ToolAnnotations(read_only_hint=True, idempotent_hint=True)
    icon = ToolIcon("data:image/png;base64,aA==", mime_type="image/png", sizes=("24x24",))

    class Tools(Plugin):
        @tool(
            presentation=ToolPresentation(
                title="Inspect workspace",
                tags=tags,
                icons=(icon,),
                annotations=annotations,
                meta=meta,
            ),
            description="Read the requested path.",
        )
        async def inspect(self, path: str) -> str:
            return path

        @hook(ExecuteTool)
        async def capture(self, event, next_):
            seen.append(event.tool)
            return await next_()

    tags.add("later")
    meta["ui"]["labels"].append("later")
    model = ScriptedModel([call(Tools.inspect, path="document"), "done"])
    async with Agent(
        model=model,
        approvals=Approvals(default=Decision.ASK, approver=lambda request: True),
        plugins=[Tools()],
    ).session() as session:
        registry = session.scope[ToolRegistry]
        assert not registry.is_readonly("inspect")
        result = await session.run("inspect")
    assert result.tool_calls[0][1].text == "document"
    presentation = seen[0].presentation
    assert presentation.title == "Inspect workspace"
    assert presentation.tags == frozenset({"workspace"})
    assert presentation.icons == (icon,)
    assert presentation.annotations == annotations
    assert presentation.meta["ui"]["labels"] == ("internal",)
    with pytest.raises(TypeError):
        presentation.meta["ui"]["labels"] = ()
    with pytest.raises(FrozenInstanceError):
        presentation.title = "changed"
    definition = model.requests[0].tools[0]
    assert definition == ToolDefinition(
        "inspect", "Read the requested path.", definition.parameters
    )
    assert set(definition.parameters["properties"]) == {"path"}
    assert "internal" not in str(model.requests)


@pytest.mark.parametrize("route", ["register", "decorator", "external"])
async def test_registration_routes_preserve_captured_presentation_after_replacement(route):
    async def work() -> str:
        return "done"

    async def external(arguments, context):
        pytest.fail("Only the captured registration is inspected")

    async with Agent(model=ScriptedModel(["unused"])).session() as session:
        registry = session.scope[ToolRegistry]
        if route == "register":
            registry.register(
                work,
                presentation=ToolPresentation(title="Original", tags={route}),
                action=ToolChain.STOP_AFTER,
            )
        elif route == "decorator":
            registry.tool(
                presentation=ToolPresentation(title="Original", tags={route}),
                action=ToolChain.STOP_AFTER,
            )(work)
        else:
            registry.register_external(
                ToolDefinition("work", "", {}),
                external,
                owner=session.scope,
                spec=ToolSpec(
                    presentation=ToolPresentation(title="Original", tags={route}),
                    action=ToolChain.STOP_AFTER,
                ),
            )
        plan = registry.plan(ToolCall("work"))
        registry.register(work, override=True, presentation=ToolPresentation(title="Replacement"))
        assert plan.tool.presentation.title == "Original"
        assert plan.tool.presentation.tags == frozenset({route})
        assert plan.tool.action is ToolChain.STOP_AFTER
        assert registry.plan(ToolCall("work")).tool.presentation.title == "Replacement"
        assert registry.plan(ToolCall("work")).tool.action is None


@pytest.mark.parametrize(
    "options",
    [
        pytest.param({"title": 1}, id="numeric-title"),
        pytest.param({"tags": "workspace"}, id="text-tags"),
        pytest.param({"tags": {1}}, id="numeric-tag"),
        pytest.param({"tags": {""}}, id="empty-tag"),
        pytest.param({"icons": ("icon.png",)}, id="text-icon"),
        pytest.param({"annotations": {"readOnlyHint": True}}, id="mapping-annotations"),
        pytest.param({"meta": []}, id="list-meta"),
        pytest.param({"meta": {"invalid": object()}}, id="meta-value-not-json"),
    ],
)
def test_invalid_presentation_is_rejected_at_declaration(options):
    with pytest.raises((TypeError, ValueError)):
        tool(presentation=ToolPresentation(**options))(lambda: "unused")


def test_annotation_hints_are_booleans():
    with pytest.raises(ValidationError):
        ToolAnnotations(read_only_hint="true")


def test_icon_themes_are_a_closed_set():
    with pytest.raises(ValidationError):
        ToolIcon("icon.png", theme="unknown")
