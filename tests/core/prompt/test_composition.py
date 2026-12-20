import pytest

from harnessed import Agent, Instructions, Plugin, PluginScope, SystemPrompt, tool
from harnessed.prompts import PromptFormat
from harnessed.testing import ScriptedModel


class Observe(Plugin):
    def instructions(self) -> tuple[str | Instructions, ...]:
        return (
            Instructions(title="Page state", text="DOM snapshot."),
            "Use the latest observation.",
        )


@pytest.mark.parametrize(
    ("format", "expected"),
    [
        (PromptFormat.PLAIN, "Role.\n\nDOM snapshot.\n\nUse the latest observation."),
        (
            PromptFormat.MARKDOWN,
            "Role.\n\n## Page state\n\nDOM snapshot.\n\nUse the latest observation.",
        ),
        (
            PromptFormat.XML,
            (
                '<section>\nRole.\n</section>\n\n<section title="Page state">'
                "\nDOM snapshot.\n</section>\n\n<section>"
                "\nUse the latest observation.\n</section>"
            ),
        ),
    ],
)
async def test_structured_prompt_formats_application_and_plugin_sections(format, expected):
    agent = Agent(
        instructions=SystemPrompt("Role.", format=format),
        plugins=[Observe()],
    )
    assert await agent.prompt.render() == expected
    assert "Observe.instructions" in str(agent.prompt)
    async with Agent(
        model=ScriptedModel([]),
        instructions=SystemPrompt("Role.", format=format),
        plugins=[Observe()],
    ).session() as session:
        assert await session.prompt.render() == expected


async def test_from_sections_snapshots_titles_in_order_and_formats_plugin_instructions():
    sections = {"Role": "Review changes.", "First step": "Read the diff."}
    prompt = SystemPrompt.from_sections(sections)
    sections.clear()
    agent = Agent(instructions=prompt, plugins=[Observe()])

    assert await agent.prompt.render() == (
        "## Role\n\nReview changes.\n\n## First step\n\nRead the diff.\n\n"
        "## Page state\n\nDOM snapshot.\n\nUse the latest observation."
    )


async def test_from_sections_keeps_titles_for_other_formats():
    prompt = SystemPrompt.from_sections({"A & B": "a < b", "Empty": ""}, format=PromptFormat.XML)
    agent = Agent(instructions=prompt)
    assert await agent.prompt.render() == '<section title="A &amp; B">\na &lt; b\n</section>'


@pytest.mark.parametrize(
    "sections",
    [
        pytest.param([("Role", "Review.")], id="pairs"),
        pytest.param({None: "Review."}, id="title-not-text"),
        pytest.param({"Role": 42}, id="content-not-text"),
    ],
)
def test_from_sections_requires_a_mapping_of_strings(sections):
    with pytest.raises(TypeError):
        SystemPrompt.from_sections(sections)


def test_from_sections_rejects_multiline_titles():
    with pytest.raises(ValueError, match="single-line"):
        SystemPrompt.from_sections({"Two\nlines": "Review."})


@pytest.mark.parametrize("instructions", ["Role.", SystemPrompt("Role.")])
async def test_model_receives_application_and_plugin_instructions(instructions):
    model = ScriptedModel(["Done."])
    agent = Agent(model=model, instructions=instructions, plugins=[Observe()])
    await agent.run("Go")
    assert model.requests[0].messages[0].text == (
        "Role.\n\nDOM snapshot.\n\nUse the latest observation."
    )


def test_only_selected_configuration_is_evaluated_once():
    calls = []

    class Feature(Plugin):
        def instructions(self) -> str:
            calls.append(self)
            return str(len(calls))

    feature = Feature()
    agent = Agent(plugins=[feature])
    assert calls == [feature]
    assert agent.prompt.entries[0].section.text == "1"


async def test_configuration_is_not_recomputed_per_session():
    calls = []

    class Feature(Plugin):
        def instructions(self) -> str:
            calls.append(self)
            return "Configured."

    agent = Agent(
        model=ScriptedModel([]),
        plugins=[Feature()],
    )
    async with agent.session() as first:
        assert await first.prompt.render() == "Configured."
    async with agent.session() as second:
        assert await second.prompt.render() == "Configured."
    assert len(calls) == 1


async def test_plugin_text_is_one_untitled_section():
    class Calculator(Plugin):
        def instructions(self) -> str:
            return "Use add."

    agent = Agent(instructions="Role.", plugins=[Calculator()])
    assert await agent.prompt.render() == "Role.\n\nUse add."
    assert "Calculator.instructions" in str(agent.prompt)


@pytest.mark.parametrize(
    "value", [None, 42, SystemPrompt("Legacy."), ("Text.", SystemPrompt("Nested."))]
)
def test_plugin_provider_rejects_unsupported_content(value):
    class Invalid(Plugin):
        def instructions(self):
            return value

    with pytest.raises(TypeError, match=r"Invalid.instructions.*text, Instructions, or a tuple"):
        Agent(plugins=[Invalid()])


async def test_none_is_normalized_and_nested_documents_inherit_outer_format():
    agent = Agent(
        instructions=SystemPrompt(
            None,
            SystemPrompt(Instructions(title="Nested", text='a < b & "c"'), format=PromptFormat.XML),
            None,
            format=PromptFormat.MARKDOWN,
        )
    )
    assert len(agent.prompt.entries) == 1
    assert await agent.prompt.render() == '## Nested\n\na < b & "c"'
    assert SystemPrompt(None, "A", None).sections == ("A",)


async def test_xml_escaping_and_empty_sections():
    agent = Agent(
        instructions=SystemPrompt(
            Instructions(title='A & "B"', text='a < b & "c"'),
            Instructions(title="Empty", text=""),
            "Untitled.",
            format=PromptFormat.XML,
        )
    )
    assert await agent.prompt.render() == (
        '<section title=\'A &amp; "B"\'>\na &lt; b &amp; "c"\n</section>'
        "\n\n<section>\nUntitled.\n</section>"
    )


@pytest.mark.parametrize(
    "value", [42, pytest.param(("text",), id="tuple"), pytest.param(["text"], id="list")]
)
def test_invalid_parts_fail_at_document_construction(value):
    with pytest.raises(TypeError, match="SystemPrompt sections"):
        SystemPrompt(value)


def test_instructions_take_their_text_by_keyword():
    with pytest.raises(TypeError):
        Instructions("text")


def test_instructions_reject_content_that_is_not_text():
    with pytest.raises(TypeError):
        Instructions(text=42)


def test_instructions_reject_multiline_titles():
    with pytest.raises(ValueError):
        Instructions(title="Two\nlines")


@pytest.mark.parametrize(
    "options",
    [
        pytest.param({"exclude": ()}, id="exclude"),
        pytest.param({"unplaced": "append"}, id="unplaced"),
    ],
)
def test_removed_system_prompt_options_have_no_aliases(options):
    with pytest.raises(TypeError):
        SystemPrompt(**options)


def test_agent_has_no_system_prompt_argument():
    with pytest.raises(TypeError):
        Agent(system_prompt="Old keyword")


def test_agent_rejects_instructions_that_are_not_prompt_content():
    with pytest.raises(TypeError, match="instructions"):
        Agent(instructions=42)


async def test_content_values_have_no_reference_identity_or_implicit_deduplication():
    section = Instructions(text="Same.")
    agent = Agent(instructions=SystemPrompt(section, section, "Same."))
    assert await agent.prompt.render() == "Same.\n\nSame.\n\nSame."


async def test_prompt_order_is_independent_of_dependency_setup_order():
    started = []

    class Backend:
        pass

    class Consumer(Plugin, needs=(Backend,)):
        def instructions(self) -> str:
            return "Consumer first."

        async def setup(self, scope: PluginScope) -> None:
            started.append("consumer")

    class Provider(Plugin):
        def instructions(self) -> str:
            return "Provider second."

        async def setup(self, scope: PluginScope) -> None:
            scope.provide(Backend, Backend())
            started.append("provider")

    agent = Agent(
        model=ScriptedModel([]),
        plugins=[Consumer(), Provider()],
    )
    async with agent.session() as session:
        assert started == ["provider", "consumer"]
        assert await session.prompt.render() == "Consumer first.\n\nProvider second."


def test_async_instruction_providers_are_rejected_at_class_definition():
    with pytest.raises(TypeError, match="synchronous"):

        class Invalid(Plugin):
            async def instructions(self) -> str:
                return "Invalid."


def test_instruction_provider_name_is_reserved_for_content():
    with pytest.raises(TypeError, match="reserved"):

        class Invalid(Plugin):
            @tool(readonly=True)
            def instructions(self) -> str:
                return "Not a tool."


async def test_additive_plugin_instances_keep_all_blocks_in_list_order():
    class Named(Plugin):
        def instructions(self) -> str:
            return self.name

    agent = Agent(
        plugins=[Named(name="one"), Named(name="two"), Named(name="one")],
    )
    assert await agent.prompt.render() == "one\n\ntwo\n\none"
