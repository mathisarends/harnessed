from harnessed.kernel import PluginScope
from harnessed.plugin import Plugin

from .system import SystemPromptStore
from .values import PromptComposition, SystemPrompt


class PromptRenderer(Plugin, slot="prompt", needs=(SystemPromptStore,)):
    """Render the composed system prompt once when a session opens.

    ``document`` holds the application's own instructions. The composition adds
    each listed plugin's block after it. A harness mounts this plugin for the
    ``SystemPrompt`` in its list.
    """

    def __init__(self, document: str | SystemPrompt | None = None) -> None:
        super().__init__()
        if document is not None and not isinstance(document, str | SystemPrompt):
            raise TypeError("PromptRenderer requires text or a SystemPrompt")
        self.document = document if isinstance(document, SystemPrompt) else SystemPrompt(document)

    async def setup(self, scope: PluginScope) -> None:
        composition = scope.get(PromptComposition)
        if composition is None:
            # An isolated mount has no composition, so only the document is rendered.
            composition = PromptComposition(self.document)
        rendered = await composition.render(scope)
        scope[SystemPromptStore].fixed(rendered, format=composition.format, owner=scope)
