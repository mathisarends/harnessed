from dataclasses import replace

from harnessed.kernel import PluginScope, PluginSpec
from harnessed.plugin import Plugin
from harnessed.prompts import SystemPromptStore
from harnessed.tools import ToolRegistry


class RuntimeServices(Plugin):
    """Provide the tool registry and the system prompt store every plugin builds on.

    A session mounts this before the agent's plugins; ``describe()`` lists it as fixed.
    """

    async def setup(self, scope: PluginScope) -> None:
        scope.provide(ToolRegistry, ToolRegistry(scope))
        scope.provide(SystemPromptStore, SystemPromptStore(scope))

    def _as_plugin_spec(self) -> PluginSpec:
        spec = super()._as_plugin_spec()
        return replace(spec, provides=(ToolRegistry, SystemPromptStore))
