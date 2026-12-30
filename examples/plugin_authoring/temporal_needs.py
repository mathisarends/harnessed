"""Run with: uv run python -m examples.plugin_authoring.temporal_needs"""

import asyncio
from dataclasses import dataclass
from typing import override

from harnessed import Plugin, PluginScope, needs, tool
from harnessed.kernel import Emit, Scope
from harnessed.models import ToolCall
from harnessed.prompts import SystemPromptStore
from harnessed.tools import ToolRegistry


@dataclass(frozen=True, slots=True)
class BrowserTab:
    name: str

    async def title(self) -> str:
        return f"Title from {self.name}"


class PageChanged(Emit):
    pass


class TabTools(Plugin):
    browser = needs(BrowserTab)
    prompt = needs(SystemPromptStore)

    @override
    async def setup(self, scope: PluginScope) -> None:
        print(f"Setup with {self.browser.name}")
        self.prompt.fixed(f"Current browser: {self.browser.name}")
        scope.on(PageChanged, lambda _: print(f"Listener with {self.browser.name}"))
        scope.effect(lambda: print(f"Custom effect cleaned for {self.browser.name}"))

    @tool(readonly=True, description="Read the current page title.")
    async def title(self) -> str:
        return await self.browser.title()

    @override
    async def teardown(self, scope: PluginScope) -> None:
        print(f"Teardown with {self.browser.name}")


async def main() -> None:
    async with Scope() as scope:
        scope.provide(ToolRegistry, ToolRegistry(scope))
        scope.provide(SystemPromptStore, SystemPromptStore(scope))
        feature = await scope.plugin(TabTools())
        print("Before browser:", feature.status)

        remove = scope.provide(BrowserTab, BrowserTab("local browser"))
        await scope.settle()
        print("Available:", feature.status)
        print((await scope[ToolRegistry].execute(ToolCall("title"))).content)
        prompt = await scope[SystemPromptStore].render()
        print("Prompt:", prompt)
        await scope.dispatch(PageChanged())

        await remove()
        await scope.settle()
        print("After service removal:", feature.status)
        visible = [definition.name for definition in scope[ToolRegistry].definitions]
        print("Visible tools:", visible)
        prompt = await scope[SystemPromptStore].render()
        print("Prompt after removal:", repr(prompt))
        await scope.dispatch(PageChanged())

        scope.provide(BrowserTab, BrowserTab("replacement browser"))
        await scope.settle()
        print("Recomposed:", feature.status)
        print((await scope[ToolRegistry].execute(ToolCall("title"))).content)
        prompt = await scope[SystemPromptStore].render()
        print("Fresh prompt:", prompt)
        await scope.dispatch(PageChanged())

        # Permanent removal: this recipe will no longer restart.
        await feature.aclose()
        print("Explicitly disposed:", feature.status)


if __name__ == "__main__":
    asyncio.run(main())
