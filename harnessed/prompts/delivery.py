from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import replace
from functools import wraps
from typing import Any

from harnessed.kernel import PluginLike, PluginSpec, Scope, as_plugin_spec

from .system import SystemPromptStore
from .values import PromptComposition, PromptContribution, SystemPrompt


def runtime_sections(plugin: PluginLike, contribution: PromptContribution) -> PluginSpec:
    spec = as_plugin_spec(plugin)
    if contribution.instructions is None:
        return spec

    @wraps(spec.factory)
    async def mount(scope: Scope, *args: Any, **kwargs: Any) -> AsyncGenerator[object, None]:
        async with asynccontextmanager(spec.factory)(scope, *args, **kwargs) as instance:
            store = scope[SystemPromptStore]
            document = SystemPrompt(format=store.format)
            composition = PromptComposition(document, (contribution,))
            text = await composition.render(scope)
            if text:
                store.section(text, owner=scope)
            yield instance

    return replace(
        spec,
        factory=mount,
    )
