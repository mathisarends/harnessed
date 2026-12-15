import pytest

from harnessed import (
    Agent,
    Approvals,
    Compaction,
    Context,
    Decision,
    Plugin,
    ReActLoop,
    ServerSideCompaction,
    Service,
    SystemPrompt,
    tool,
)
from harnessed.context import TokenCounter
from harnessed.context.tokens import ApproximateTokenCounter
from harnessed.errors import ConfigError
from harnessed.models import Model, ToolStatus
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


async def test_an_agent_places_its_defaults_before_the_listed_plugins():
    agent = Agent(model=_scripted(call("ping"), "done"), plugins=[Silent()])
    assert [(row.name, row.slot) for row in agent.describe().plugins] == [
        ("Service", "model"),
        ("TokenEstimates", None),
        ("Context", "context"),
        ("PromptRenderer", "prompt"),
        ("Approvals", "approvals"),
        ("ReActLoop", "loop"),
        ("SkillTools", "skill_tools"),
        ("Silent", None),
    ]
    result = await agent.run("ping")
    ((_, output),) = result.tool_calls
    assert output.status is ToolStatus.OK
    assert result.text == "done"


async def test_plugin_instructions_render_without_application_instructions():
    agent = Agent(model=_scripted(), plugins=[Notes()])
    assert [entry.origin for entry in agent.prompt.entries] == ["Notes.instructions"]
    async with agent.session() as session:
        assert await session.prompt.render() == "Keep notes short."
    assert Agent(plugins=[Silent()]).prompt.entries == ()


@pytest.mark.parametrize("instructions", ["Be brief.", SystemPrompt("Be brief.")])
async def test_application_instructions_precede_plugin_instructions(instructions):
    agent = Agent(model=_scripted(), instructions=instructions, plugins=[Notes()])
    async with agent.session() as session:
        assert await session.prompt.render() == "Be brief.\n\nKeep notes short."


async def test_a_model_service_fills_the_model_slot_without_the_model_argument():
    agent = Agent(plugins=[Service(Model, _scripted("listed"))])
    assert agent.describe().model == "scripted"
    result = await agent.run("hello")
    assert result.text == "listed"


@pytest.mark.parametrize("value", [_scripted(), SystemPrompt("Be brief."), "Be brief."])
def test_the_plugin_list_rejects_values_that_have_their_own_argument(value):
    with pytest.raises(TypeError, match="Expected a Plugin instance"):
        Agent(plugins=[value])


def test_the_description_lists_the_fixed_services_apart_from_the_plugins():
    described = Agent().describe()
    (services,) = described.fixed
    assert services.provides == (ToolRegistry, SystemPromptStore)
    assert described.plugins[0].provides == (TokenCounter,)
    assert "Fixed\n  RuntimeServices" in str(described)


async def test_a_counter_listed_after_the_estimates_replaces_them():
    counter = ApproximateTokenCounter()
    agent = Agent(model=_scripted(), plugins=[Service(TokenCounter, counter)])
    assert [plugin.provides for plugin in agent.describe().plugins].count((TokenCounter,)) == 2
    async with agent.session() as session:
        assert session.scope[TokenCounter] is counter


def test_the_description_names_the_model_and_the_loop():
    described = Agent(model=_scripted(), loop=ReActLoop(max_parallel_tools=7)).describe()
    assert described.model == "scripted"
    assert described.loop is not None
    assert "max_parallel_tools=7" in described.loop
    assert Agent().describe().model is None


async def test_a_session_without_a_model_does_not_open():
    with pytest.raises(LookupError, match="Model"):
        async with Agent().session():
            pytest.fail("A session without a model must not open")


async def test_a_mounted_context_needs_a_summarization_model_instead_of_its_name():
    named = Context(compaction=Compaction(llm="test"))
    async with Agent(model=_scripted()).session() as session:
        with pytest.raises(ConfigError, match="names a model"):
            await session.mount(named)


async def test_agent_rejects_unsupported_server_compaction_before_the_first_turn():
    model = _scripted()
    context = Context(compaction=ServerSideCompaction(threshold_tokens=8000))
    with pytest.raises(ConfigError, match=r"ServerSideCompaction.*scripted.*fallback"):
        async with Agent(model=model, context=context).session():
            pytest.fail("A required capability must be validated before the session opens")
    assert model.requests == []


async def test_server_compaction_is_checked_when_a_plugin_supplies_the_model():
    context = Context(compaction=ServerSideCompaction(threshold_tokens=8000))
    agent = Agent(context=context, plugins=[Service(Model, _scripted())])
    with pytest.raises(ConfigError, match=r"ServerSideCompaction.*scripted"):
        async with agent.session():
            pytest.fail("A model mounted after the context policy must pass the same check")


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
