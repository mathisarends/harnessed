import pytest

from harnessed import (
    Agent,
    Approvals,
    Compaction,
    Context,
    Decision,
    Harness,
    Plugin,
    ReActLoop,
    ServerSideCompaction,
    Service,
    SystemPrompt,
    TokenEstimates,
    tool,
)
from harnessed.context import ContextMeter, TokenCounter
from harnessed.context.budget import ContextBudget
from harnessed.context.tokens import ApproximateTokenCounter
from harnessed.context.tool_output_limit import ToolOutputLimit
from harnessed.errors import ConfigError, PluginConflict, PluginDependencyError
from harnessed.kernel import MissingService
from harnessed.models import Model, ModelRequest, ToolStatus
from harnessed.prompts import SystemPromptStore
from harnessed.testing import ScriptedModel, call
from harnessed.tools import ToolRegistry


class Notes(Plugin):
    def instructions(self) -> str:
        return "Keep notes short."

    @tool
    def save(self, text: str) -> str:
        """Save a note."""
        return f"saved {text}"


class Silent(Plugin):
    @tool
    def ping(self) -> str:
        """Answer a ping."""
        return "pong"


def _scripted(*script: object) -> ScriptedModel:
    return ScriptedModel(list(script))


async def test_a_harness_mounts_only_the_listed_plugins():
    harness = Harness(_scripted(call("ping"), "done"), ReActLoop(max_parallel_tools=3), Silent())
    names = [row.name for row in harness.describe().plugins]
    assert names == ["PromptRenderer", "Service", "ReActLoop", "Silent"]
    async with harness.session() as session:
        assert Approvals not in session.scope
        assert ContextBudget not in session.scope
        assert session.scope[ToolOutputLimit].max_chars == ToolOutputLimit().max_chars
        result = await session.run("ping")
    ((_, output),) = result.tool_calls
    # Without an approval policy in the list, a side-effecting tool runs.
    assert output.status is ToolStatus.OK
    assert result.text == "done"


def test_a_harness_requires_a_loop():
    with pytest.raises(ConfigError, match="'loop' slot"):
        Harness(_scripted(), Silent())


async def test_plugin_instructions_render_without_a_listed_system_prompt():
    harness = Harness(_scripted(), ReActLoop(), Notes())
    assert [entry.origin for entry in harness.prompt.entries] == ["Notes.instructions"]
    async with harness.session() as session:
        assert await session.prompt.render() == "Keep notes short."
    assert Harness(_scripted(), ReActLoop(), Silent()).prompt.entries == ()


def test_the_prompt_renderer_mounts_where_the_system_prompt_stands():
    slots = [
        row.slot for row in Harness(_scripted(), SystemPrompt("x"), ReActLoop()).describe().plugins
    ]
    assert slots == ["model", "prompt", "loop"]
    slots = [row.slot for row in Harness(_scripted(), ReActLoop()).describe().plugins]
    assert slots == ["prompt", "model", "loop"]


async def test_the_prompt_renderer_document_precedes_plugin_instructions():
    harness = Harness(_scripted(), SystemPrompt("Be brief."), ReActLoop(), Notes())
    async with harness.session() as session:
        assert await session.prompt.render() == "Be brief.\n\nKeep notes short."


def test_a_listed_model_fills_the_model_slot():
    model = _scripted()
    harness = Harness(model, ReActLoop())
    (published,) = (plugin for plugin in harness.plugins if isinstance(plugin, Service))
    assert published.value is model
    assert harness.describe().plugins[1].slot == "model"
    assert Harness(Service(Model, model), ReActLoop()).describe().model == "scripted"
    with pytest.raises(PluginConflict, match="model"):
        Harness(model, _scripted(), ReActLoop())
    with pytest.raises(TypeError, match="Plugin instance, a Model or a SystemPrompt"):
        Harness(ReActLoop(), object())  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="Plugin instance"):
        Harness(ReActLoop(), "Be brief.")  # ty: ignore[invalid-argument-type]


def test_core_slots_reject_a_second_plugin():
    with pytest.raises(PluginConflict, match="loop"):
        Harness(ReActLoop(), ReActLoop(max_parallel_tools=2))
    with pytest.raises(PluginConflict, match="context"):
        Harness(ReActLoop(), Context(), Context(max_tokens=10))
    with pytest.raises(PluginConflict, match="prompt"):
        Harness(ReActLoop(), SystemPrompt("one"), SystemPrompt("two"))


def test_the_description_lists_the_fixed_services_apart_from_the_plugins():
    described = Harness(_scripted(), ReActLoop(), TokenEstimates()).describe()
    (services,) = described.fixed
    assert services.provides == (ToolRegistry, SystemPromptStore)
    assert described.plugins[-1].provides == (TokenCounter,)
    assert "Fixed\n  RuntimeServices" in str(described)


async def test_a_counter_listed_after_the_estimates_replaces_them():
    counter = ApproximateTokenCounter()
    agent = Agent(model=_scripted(), plugins=[Service(TokenCounter, counter)])
    assert [plugin.provides for plugin in agent.describe().plugins].count((TokenCounter,)) == 2
    async with agent.session() as session:
        assert session.scope[TokenCounter] is counter


async def test_a_harness_without_a_token_counter_cannot_mount_a_plugin_that_needs_one():
    with pytest.raises(PluginDependencyError, match="Context requires TokenCounter"):
        async with Harness(_scripted(), ReActLoop(), Context()).session():
            pytest.fail("A context policy must not start without a token counter")
    # The counter may be listed after the plugin that needs it.
    async with Harness(_scripted(), ReActLoop(), Context(), TokenEstimates()).session() as session:
        assert TokenCounter in session.scope


async def test_a_harness_runs_without_a_token_counter():
    async with Harness(_scripted("done"), ReActLoop()).session() as session:
        result = await session.run("hello")
        assert TokenCounter not in session.scope
        with pytest.raises(MissingService, match="TokenCounter"):
            await session.scope[ContextMeter].measure(ModelRequest(session.messages))
    assert result.text == "done"


def test_the_description_names_the_model_and_the_loop():
    described = Harness(_scripted(), ReActLoop(max_parallel_tools=7)).describe()
    assert described.model == "scripted"
    assert described.loop is not None
    assert "max_parallel_tools=7" in described.loop
    assert Harness(ReActLoop()).describe().model is None


async def test_an_agent_is_the_harness_of_its_plugins():
    script = [call("save", text="milk"), "done"]
    agent = Agent(
        model=ScriptedModel(script),
        instructions="Be brief.",
        approvals=Approvals(deny=[Notes.save]),
        context=Context(max_tool_output_chars=512),
        loop=ReActLoop(max_parallel_tools=4),
        plugins=[Notes()],
    )
    rebuilt = Harness(*agent.plugins[1:], _scripted(*script))
    assert str(rebuilt.prompt) == str(agent.prompt)
    outcomes = []
    for composition in (agent, rebuilt):
        async with composition.session() as session:
            assert session.scope[ToolOutputLimit].max_chars == 512
            result = await session.run("save")
            ((_, output),) = result.tool_calls
            outcomes.append((output.status, output.denied_by, result.text))
    assert outcomes[0] == outcomes[1]
    assert outcomes[0][0] is ToolStatus.DENIED


async def test_a_model_plugin_fills_the_model_slot_without_the_model_argument():
    agent = Agent(plugins=[_scripted("listed")])
    assert agent.describe().model == "scripted"
    assert (await agent.run("hello")).text == "listed"


async def test_a_session_without_a_model_plugin_does_not_open():
    with pytest.raises(LookupError, match="Model"):
        async with Harness(ReActLoop()).session():
            pytest.fail("A session without a model must not open")


async def test_a_harness_needs_a_summarization_model_instead_of_its_name():
    named = Context(compaction=Compaction(llm="test"))
    with pytest.raises(ConfigError, match="names a model"):
        async with Harness(_scripted(), ReActLoop(), TokenEstimates(), named).session():
            pytest.fail("A model name must not reach a harness session")


async def test_agent_rejects_unsupported_server_compaction_before_the_first_turn():
    model = _scripted()
    context = Context(compaction=ServerSideCompaction(threshold_tokens=8000))
    with pytest.raises(ConfigError, match=r"ServerSideCompaction.*scripted.*fallback"):
        async with Agent(model=model, context=context).session():
            pytest.fail("A required capability must be validated before the session opens")
    assert model.requests == []


async def test_harness_checks_server_compaction_even_when_the_model_is_listed_last():
    policy = ServerSideCompaction(threshold_tokens=8000)
    harness = Harness(TokenEstimates(), Context(compaction=policy), ReActLoop(), _scripted())
    with pytest.raises(ConfigError, match=r"ServerSideCompaction.*scripted"):
        async with harness.session():
            pytest.fail("The plugin list must enforce the same startup check as Agent")


async def test_agent_resolves_the_fallback_model_and_keeps_server_side_compaction():
    pytest.importorskip("pydantic_ai")
    policy = ServerSideCompaction(
        threshold_tokens=8000, fallback=Compaction(llm="test", keep_last_steps=1)
    )
    agent = Agent(model=_scripted("one", "two"), context=Context(compaction=policy))
    async with agent.session() as session:
        active = session.plugin(Context).compaction
        assert isinstance(active, ServerSideCompaction)
        assert active.threshold_tokens == 8000
        assert isinstance(active.fallback.llm, Model)
        assert policy.fallback.llm == "test"
        await session.run("old " * 500)
        await session.run("keep")
        applied = await session.compact()
        assert applied is not None
        assert applied.summary == "success (no tool calls)"


async def test_an_agent_resolves_a_summarization_model_without_replacing_the_strategy():
    pytest.importorskip("pydantic_ai")

    class CustomContext(Context):
        def instructions(self) -> str:
            return "Use concise summaries."

    named = CustomContext(max_tokens=4_000, compaction=Compaction(llm="test", keep_last_steps=1))
    agent = Agent(model=ScriptedModel(["done"]), context=named)
    placed = next(plugin for plugin in agent.plugins if isinstance(plugin, CustomContext))
    assert agent.context is named
    assert isinstance(named.compaction.llm, str)
    assert isinstance(placed.compaction.llm, Model)
    assert placed.max_tokens == 4_000
    assert placed.compaction.config == named.compaction.config
    async with agent.session() as session:
        active = session.plugin(CustomContext)
        assert active.compaction is placed.compaction
        result = await session.run("Start")
    assert result.text == "done"


async def test_a_mounted_approval_policy_applies_until_it_is_removed():
    agent = Agent(
        model=ScriptedModel([call("ping"), "first", call("ping"), "second"]),
        plugins=[Silent()],
    )
    async with agent.session() as session:
        async with session.mount(Approvals(default=Decision.DENY)):
            denied = await session.run("ping")
        allowed = await session.run("ping")
    assert denied.tool_calls[0][1].status is ToolStatus.DENIED
    assert allowed.tool_calls[0][1].status is ToolStatus.OK
