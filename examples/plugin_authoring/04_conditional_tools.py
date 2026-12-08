"""Run with: uv run python -m examples.plugin_authoring.04_conditional_tools"""

import asyncio
from dataclasses import dataclass

from harnessed import Agent, Plugin, PluginConfig, Service, ToolError, needs, tool
from harnessed.testing import ScriptedModel, call


@dataclass
class PointerState:
    has_snapshot: bool = False


class PointerConfig(PluginConfig):
    clicks: bool = True


class PointerTools(Plugin[PointerConfig]):
    state = needs(PointerState)

    def _clicks_allowed(self) -> bool:
        return self.config.clicks

    @tool(readonly=True)
    async def observe(self) -> str:
        self.state.has_snapshot = True
        return "The offline example now has a snapshot."

    @tool(when=_clicks_allowed, readonly=True)
    async def click_at(self, x: float, y: float) -> str:
        # The snapshot changes between steps, so the tool refuses instead of hiding.
        if not self.state.has_snapshot:
            raise ToolError("Call observe first; there is no snapshot to click on.")
        return f"Simulated click at {x}, {y}."


async def demonstrate(*, clicks: bool) -> None:
    model = ScriptedModel(
        [
            call("click_at", x=10.0, y=20.0),
            call(PointerTools.observe),
            call("click_at", x=10.0, y=20.0),
            "done",
        ]
    )
    plugins = [
        Service(PointerState, PointerState()),
        PointerTools(config=PointerConfig(clicks=clicks)),
    ]
    async with Agent(model=model, plugins=plugins).session() as session:
        result = await session.run("Observe, then click.")
        for request in model.requests:
            offered = {definition.name for definition in request.tools}
            assert "observe" in offered and ("click_at" in offered) is clicks
        results = [output for _, output in result.tool_calls]
        statuses = ["error", "ok", "ok"] if clicks else ["unavailable", "ok", "unavailable"]
        assert [output.status for output in results] == statuses
        print(f"clicks={clicks}")
        for output in results:
            print(f"  {output.status}: {output.text}")


async def main() -> None:
    await demonstrate(clicks=True)
    await demonstrate(clicks=False)


if __name__ == "__main__":
    asyncio.run(main())
