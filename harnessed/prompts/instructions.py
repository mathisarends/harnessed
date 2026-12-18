from harnessed.kernel import PluginScope
from harnessed.plugin import Plugin

from .system import SystemPromptStore
from .values import PromptComposition, SystemPrompt


class PromptRenderer(Plugin, slot="prompt", needs=(SystemPromptStore,)):
    def __init__(self, document: str | SystemPrompt | None = None) -> None:
        super().__init__()
        if document is not None and not isinstance(document, str | SystemPrompt):
            raise TypeError("PromptRenderer requires text or a SystemPrompt")
        self.document = document if isinstance(document, SystemPrompt) else SystemPrompt(document)

    async def setup(self, scope: PluginScope) -> None:
        composition = scope.get(PromptComposition)
        if composition is None:
            composition = PromptComposition(self.document)
        rendered = await composition.render(scope)
        scope[SystemPromptStore].fixed(rendered, format=composition.format, owner=scope)
