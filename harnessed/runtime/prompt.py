from harnessed.errors import DeclarationError
from harnessed.kernel import PluginScope
from harnessed.plugin import Plugin
from harnessed.prompts import SystemPrompt, SystemPromptStore
from harnessed.prompts.values import PromptComposition


class PromptRenderer(Plugin, slot="prompt", needs=(SystemPromptStore,)):
    def __init__(self, document: str | SystemPrompt | None = None) -> None:
        super().__init__()
        self.document = _system_prompt(document)

    async def setup(self, scope: PluginScope) -> None:
        composition = scope.get(PromptComposition)
        if composition is None:
            composition = PromptComposition(self.document)
        rendered = await composition.render(scope)
        scope[SystemPromptStore].fixed(rendered, format=composition.format, owner=scope)


def _system_prompt(document: object) -> SystemPrompt:
    match document:
        case SystemPrompt():
            return document
        case str() | None:
            return SystemPrompt(document)
        case _:
            raise DeclarationError("PromptRenderer requires text or a SystemPrompt")
