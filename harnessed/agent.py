from collections.abc import Iterable, Sequence

from harnessed.approvals import Approvals
from harnessed.context import Context, ContextStrategy, TokenEstimates
from harnessed.errors import ConfigError
from harnessed.models import Model
from harnessed.models.pydantic_ai import PydanticAIModel
from harnessed.plugin import Plugin
from harnessed.prompts import SystemPrompt
from harnessed.runtime.composition import PluginValidation
from harnessed.runtime.harness import Harness
from harnessed.runtime.limits import Limits
from harnessed.runtime.loop import Loop
from harnessed.runtime.react_loop import ReActLoop
from harnessed.skills.tools import SkillTools

# A covariant sequence lets lists of concrete plugin types be nested.
type _PluginEntry = Plugin | Sequence[_PluginEntry]


class Agent(Harness):
    """A harness built from keyword arguments, with the usual defaults filled in.

    Each argument places one entry: ``model`` fills the ``model`` slot,
    ``instructions`` the ``prompt`` slot, and ``approvals``, ``context``, optional ``limits`` and
    ``loop`` their own. An agent also lists ``TokenEstimates()`` for the token
    counter and ``SkillTools()`` in the ``skill_tools`` slot. All of them mount
    before ``plugins``, and model names are resolved through PydanticAI.
    ``agent.plugins`` and ``agent.describe()`` show the resulting list.
    """

    def __init__(
        self,
        *,
        model: Model | str | None = None,
        instructions: str | SystemPrompt | None = None,
        approvals: Approvals | None = None,
        context: ContextStrategy | None = None,
        limits: Limits | None = None,
        plugins: Iterable[_PluginEntry] = (),
        loop: Loop | None = None,
        plugin_validation: PluginValidation = PluginValidation.ERROR,
    ) -> None:
        if loop is None:
            loop = ReActLoop()
        if not isinstance(loop, Loop):
            raise ConfigError("loop must be a Loop such as ReActLoop")
        self.loop = loop
        self.model = _resolve_model(model)
        if context is None:
            context = Context()
        if not isinstance(context, ContextStrategy):
            raise ConfigError("context must be a ContextStrategy such as Context")
        self.context = context
        if limits is not None and not isinstance(limits, Limits):
            raise ConfigError("limits must be a Limits policy")
        self.limits = limits
        self.approvals = Approvals() if approvals is None else approvals
        if not isinstance(self.approvals, Approvals):
            raise ConfigError("approvals must be an Approvals policy")
        if instructions is not None and not isinstance(instructions, str | SystemPrompt):
            raise TypeError("instructions must be text or a SystemPrompt")
        self.instructions = instructions
        document = (
            instructions if isinstance(instructions, SystemPrompt) else SystemPrompt(instructions)
        )
        core: list[Plugin | Model | SystemPrompt] = []
        if self.model is not None:
            core.append(self.model)
        # The counter precedes the context policy that needs it, which keeps the mount order.
        core.extend((TokenEstimates(), _with_resolved_models(self.context), document))
        core.extend((self.approvals, loop, SkillTools()))
        if limits is not None:
            core.append(limits)
        super().__init__(*core, *plugins, plugin_validation=plugin_validation)


def _resolve_model(value: Model | str | None) -> Model | None:
    if isinstance(value, str):
        return PydanticAIModel(value)
    if value is None or isinstance(value, Model):
        return value
    raise ConfigError(
        "model must implement harnessed.models.Model; wrap native models with PydanticAIModel"
    )


def _with_resolved_models(context: ContextStrategy) -> ContextStrategy:
    """Replace a summarization model name with its model; other settings are kept."""
    if not isinstance(context, Context):
        return context
    compaction = context.summary_policy
    if compaction is None or not isinstance(compaction.llm, str):
        return context
    model = PydanticAIModel(compaction.llm)
    return context.with_compaction_model(model)
