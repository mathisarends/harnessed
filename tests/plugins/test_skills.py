import json
from contextlib import contextmanager
from pathlib import Path
from zipfile import Path as ZipPath
from zipfile import ZipFile

import pytest

from harnessed import Agent, Compaction, Context, Instructions, Skill, SkillTools, SystemPrompt
from harnessed.errors import ConfigError
from harnessed.models import SystemMessage, ToolCall, ToolMessage, ToolStatus, UserMessage
from harnessed.plugins import Rules, Skills, ToolOutputPreview, when
from harnessed.skills import SkillCatalog, SkillDirectory
from harnessed.testing import ExtractiveSummarizer, ScriptedModel, call
from harnessed.tools import ToolRegistry
from tests._skills import own_tools

LOADED_SKILLS = "harnessed.skills.loaded"


def folder(
    parent,
    name="pdf-forms",
    description="Fill PDF forms.",
    body="Read reference.md first.",
    extra="",
):
    root = parent / name
    root.mkdir(parents=True, exist_ok=True)
    (root / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n{extra}---\n{body}",
        encoding="utf-8",
        newline="",
    )
    return root


async def execute(session, tool_name, **arguments):
    return await session.scope[ToolRegistry].execute(ToolCall(tool_name, arguments))


async def test_resource_reader_uses_the_current_catalog_after_runtime_mount(tmp_path):
    root = folder(tmp_path)
    (root / "reference.md").write_text("Use field names.", encoding="utf-8")
    notes = Skill(name="notes", description="Write notes.", instructions="Be concise.")
    agent = Agent(model=ScriptedModel([]), plugins=[Skills(notes)])
    async with agent.session() as session:
        reader = session.tools["read_skill_file"]
        async with session.mount(Skills(tmp_path)):
            result = await execute(
                session, "read_skill_file", name="pdf-forms", path="reference.md"
            )
            assert result.status is ToolStatus.OK and result.text == "Use field names."
            assert session.tools["read_skill_file"] == reader
        result = await execute(session, "read_skill_file", name="pdf-forms", path="reference.md")
        assert result.is_error and result.text == "Unknown skill: pdf-forms"
        assert session.tools["read_skill_file"] == reader


async def test_catalog_reads_only_frontmatter_once_per_session_and_loads_body_fresh(
    tmp_path, monkeypatch
):
    root = folder(tmp_path)
    (root / "reference.md").write_text("Use field names.", encoding="utf-8")
    phases = []
    original_open = Path.open

    class ReadProbe:
        def __init__(self, stream):
            self.stream = stream

        def __iter__(self):
            return iter(self.stream)

        def readline(self):
            return self.stream.readline()

        def read(self):
            phases[-1] = True
            return self.stream.read()

    @contextmanager
    def tracked_open(path, *args, **kwargs):
        with original_open(path, *args, **kwargs) as stream:
            mode = kwargs.get("mode", args[0] if args else "r")
            if path == root / "SKILL.md" and "r" in mode:
                phases.append(False)
                yield ReadProbe(stream)
            else:
                yield stream

    monkeypatch.setattr(Path, "open", tracked_open)
    recipe = Skills(tmp_path)
    instructions = tmp_path / "instructions.md"
    instructions.write_text("Fixed project rules.", encoding="utf-8")
    app = Agent(
        model=ScriptedModel([]),
        plugins=[recipe],
        instructions=SystemPrompt(Instructions.from_file(path=instructions)),
    )
    assert phases == []
    async with app.session() as session:
        assert phases == [False]
        prompt = await session.prompt.render()
        assert "Fill PDF forms." in prompt and "Read reference.md first." not in prompt
        folder(tmp_path, description="Updated description.", body="Fresh instructions.")
        result = await execute(session, "load_skill", name="pdf-forms")
        assert result.status == ToolStatus.OK
        loaded = json.loads(result.text)
        assert loaded["instructions"] == "Fresh instructions."
        assert loaded["directory"] == str(root.resolve()) and "reference.md" in loaded["files"]
        assert phases == [False, True] and await session.prompt.render() == prompt
    async with app.session() as session:
        assert "Updated description." in await session.prompt.render()
        assert phases == [False, True, False]


async def test_earlier_sources_win_and_catalog_metadata_and_shadows_are_inspectable(tmp_path):
    root = folder(
        tmp_path, extra="license: MIT\nmetadata:\n  author: example\nallowed-tools: Shell\n"
    )
    inline = Skill(
        name="pdf-forms", description="Inline winner.", instructions="Inline instructions."
    )
    skills = Skills(inline, Skill.from_dir(root))
    app = Agent(
        model=ScriptedModel([]),
        plugins=[skills],
    )
    async with app.session() as session:
        (entry,) = session.scope[SkillCatalog].entries
        assert entry.source is inline and entry.shadows == (str(root.resolve()),)
        assert "Inline winner." in await session.prompt.render()
        assert (
            json.loads((await execute(session, "load_skill", name="pdf-forms")).text)[
                "instructions"
            ]
            == "Inline instructions."
        )
    skills_4 = Skills(root.parent)
    async with Agent(
        model=ScriptedModel([]),
        plugins=[skills_4],
    ).session() as session:
        (entry,) = session.scope[SkillCatalog].entries
        assert entry.info.metadata["license"] == "MIT"
        assert entry.info.metadata["metadata"]["author"] == "example"
        assert entry.info.metadata["allowed-tools"] == "Shell"
        assert json.loads(entry.info.model_dump_json())["metadata"]["license"] == "MIT"
        with pytest.raises(TypeError):
            entry.info.metadata["license"] = "modified"


async def test_inline_skills_work_without_yaml_and_directory_sources_name_the_extra(
    monkeypatch, tmp_path
):
    import builtins

    original = builtins.__import__

    def missing(name, *args, **kwargs):
        if name == "yaml":
            raise ImportError("missing YAML")
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", missing)
    inline = Skill(name="notes", description="Write notes.", instructions="Keep notes concise.")
    skills_5 = Skills(inline)
    async with Agent(
        model=ScriptedModel([]),
        plugins=[skills_5],
    ).session() as session:
        result = await execute(session, "load_skill", name="notes")
        assert result.status == ToolStatus.OK and "Keep notes concise." in result.text
        assert (
            await execute(session, "read_skill_file", name="notes", path="file.md")
        ).status == ToolStatus.ERROR
    with pytest.raises(ConfigError, match=r"uv add 'harnessed\[skills\]'"):
        Skills(Skill.from_dir(tmp_path))


async def test_an_application_location_names_a_folder_of_skills(tmp_path):
    folder(tmp_path / "skills")
    archive = tmp_path / "skills.zip"
    with ZipFile(archive, "w") as zipped:
        declaration = "---\nname: release-notes\ndescription: Write notes.\n---\nGroup."
        zipped.writestr("skills/release-notes/SKILL.md", declaration)
    skills = Skills(str(tmp_path / "skills"), ZipPath(archive, "skills/"))
    async with Agent(model=ScriptedModel([]), plugins=[skills]).session() as session:
        entries = session.scope[SkillCatalog].entries
        assert [entry.info.name for entry in entries] == ["pdf-forms", "release-notes"]


@pytest.mark.parametrize(
    "path", ["../secret.txt", "/secret.txt", r"C:\secret.txt", r"..\secret.txt", "C:secret.txt"]
)
async def test_resource_paths_cannot_escape_the_selected_skill(tmp_path, path):
    root = folder(tmp_path)
    (tmp_path / "secret.txt").write_text("private", encoding="utf-8")
    skills = Skills(Skill.from_dir(root))
    async with Agent(
        model=ScriptedModel([]),
        plugins=[skills],
    ).session() as session:
        result = await execute(session, "read_skill_file", name="pdf-forms", path=path)
        assert result.status == ToolStatus.ERROR and "private" not in result.text


async def test_resource_symlinks_cannot_escape_and_scripts_are_only_read(tmp_path):
    root = folder(tmp_path)
    scripts = root / "scripts"
    scripts.mkdir()
    sentinel = tmp_path / "executed"
    script = f"from pathlib import Path\nPath({str(sentinel)!r}).write_text('executed')\n"
    (scripts / "run.py").write_text(script, encoding="utf-8", newline="")
    outside = tmp_path / "private.txt"
    outside.write_text("private", encoding="utf-8")
    try:
        (root / "outside.txt").symlink_to(outside)
    except OSError:
        pytest.skip("Creating file symlinks is unavailable on this host")
    skills = Skills(Skill.from_dir(root))
    async with Agent(
        model=ScriptedModel([]),
        plugins=[skills],
    ).session() as session:
        result = await execute(session, "read_skill_file", name="pdf-forms", path="outside.txt")
        assert result.status == ToolStatus.ERROR and "private" not in result.text
        assert (
            await execute(session, "read_skill_file", name="pdf-forms", path="scripts/run.py")
        ).text == script
        assert not sentinel.exists()
        files = json.loads((await execute(session, "load_skill", name="pdf-forms")).text)["files"]
        assert "scripts/run.py" in files and "outside.txt" not in files


@pytest.mark.parametrize(
    "name",
    ["", "UPPER", "CAFÉ", "-leading", "trailing-", "two--hyphens", "has space", "a/b", "x" * 65],
)
def test_inline_names_follow_the_format(name):
    with pytest.raises(ValueError):
        Skill(name=name, description="Description.", instructions="Instructions.")


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("café", "café"),
        ("cafe\u0301", "café"),
        ("数据分析", "数据分析"),
        ("１２３", "123"),
        (" notes ", "notes"),
        ("é" * 64, "é" * 64),
        ("e\u0301" * 64, "é" * 64),
    ],
)
def test_inline_names_use_reference_unicode_normalization(name, expected):
    skill = Skill(name=name, description="Description.", instructions="Instructions.")
    assert skill.name == expected


@pytest.mark.parametrize("name", ["café", "cafe\u0301", "数据分析", "１２３"])
async def test_unicode_directory_skills_can_be_discovered_and_loaded(tmp_path, name):
    root = folder(tmp_path, name=name)
    model = ScriptedModel([call("load_skill", name=name), "loaded"])
    async with Agent(model=model, plugins=[Skills(tmp_path)]).session() as session:
        (entry,) = session.scope[SkillCatalog].entries
        assert entry.source == SkillDirectory(root.resolve())
        result = await session.run("Load the skill.")
        loaded = result.tool_calls[0][1]
        assert loaded.status is ToolStatus.OK
        assert json.loads(loaded.text)["name"] == entry.info.name
        assert json.loads(loaded.text)["instructions"] == "Read reference.md first."


@pytest.mark.parametrize("name", ["123", "0123", "on", "off", "null", "true"])
async def test_unquoted_frontmatter_scalars_remain_strings(tmp_path, name):
    folder(
        tmp_path,
        name=name,
        description="on",
        extra=(
            "license: 1\ncompatibility: false\nallowed-tools: off\nmetadata:\n"
            "  version: 1.0\n  on: false\n  released: 2026-11-08\n  empty: null\n"
        ),
    )
    async with Agent(model=ScriptedModel([]), plugins=[Skills(tmp_path)]).session() as session:
        (entry,) = session.scope[SkillCatalog].entries
        assert entry.info.name == name
        assert entry.info.description == "on"
        assert entry.info.metadata == {
            "license": "1",
            "compatibility": "false",
            "allowed-tools": "off",
            "metadata": {
                "version": "1.0",
                "on": "false",
                "released": "2026-11-08",
                "empty": "null",
            },
        }


@pytest.mark.parametrize(
    "header",
    [
        "name: pdf-forms\ndescription: First\ndescription: Duplicate\n",
        "name: different\ndescription: Description\n",
        "name: pdf-forms\ndescription: ''\n",
        "name: pdf-forms\ndescription: Description\nmetadata:\n  version: [one, two]\n",
        "name: pdf-forms\ndescription: Description\ncompatibility:\n",
        "name: pdf-forms\ndescription: Description\nlicense: [MIT]\n",
        "name: pdf-forms\ndescription: Description\nmetadata:\n  version: 1\n  version: 2\n",
    ],
)
async def test_invalid_frontmatter_fails_at_session_open_with_its_path(tmp_path, header):
    root = tmp_path / "pdf-forms"
    root.mkdir()
    (root / "SKILL.md").write_text(f"---\n{header}---\nInstructions.", encoding="utf-8")
    skills = Skills(tmp_path)
    app = Agent(
        model=ScriptedModel([]),
        plugins=[skills],
    )
    with pytest.raises(ConfigError, match=r"SKILL.md"):
        async with app.session():
            pass


async def test_missing_sources_are_checked_at_session_open_not_at_construction(tmp_path):
    skills = Skills(tmp_path / "missing")
    app = Agent(
        model=ScriptedModel([]),
        plugins=[skills],
    )
    with pytest.raises(ConfigError, match="missing"):
        async with app.session():
            pass
    root = folder(tmp_path / "missing")
    async with app.session() as session:
        assert session.scope[SkillCatalog].entries[0].source == SkillDirectory(root.resolve())


async def test_complete_skill_output_is_never_truncated_or_spilled_and_needs_no_approval():
    instructions = "Complete instructions.\n" * 2000
    model = ScriptedModel([call("load_skill", name="notes"), "loaded"])
    skills = Skills(Skill(name="notes", description="Write notes.", instructions=instructions))
    spill_9 = ToolOutputPreview(threshold_tokens=1)
    async with Agent(
        model=model, plugins=[skills, spill_9], context=Context(max_tool_output_chars=256)
    ).session() as session:
        result = (await session.run("Load the notes skill")).tool_calls[0][1]
        assert result.status == ToolStatus.OK and result.spill is None and result.truncation is None
        assert json.loads(result.text)["instructions"] == instructions
        assert not session.log.approvals.records


async def test_retained_skill_keeps_the_tool_result_and_next_user_question_last():
    skill = Skill(name="testing", description="Run tests.", instructions="Run pytest.")
    model = ScriptedModel([call("load_skill", name="testing"), "Tests passed.", "Port 8000."])
    async with Agent(model=model, plugins=[Skills(skill)]).session() as session:
        await session.run("Run the tests.")
        await session.run("Which port?")

    _, continuation, next_turn = model.requests
    assert isinstance(continuation.messages[-1], ToolMessage)
    assert json.loads(continuation.messages[-1].text)["instructions"] == skill.instructions
    assert isinstance(next_turn.messages[0], SystemMessage)
    retained = next_turn.messages[1]
    assert retained.id == "skill:testing" and skill.instructions in retained.text
    assert isinstance(next_turn.messages[-1], UserMessage)
    assert next_turn.messages[-1].text == "Which port?"


async def test_loaded_instructions_survive_compaction_and_restart_from_the_log(tmp_path):
    original = "Keep the first failing assertion and the exact command."
    skill = Skill(name="testing", description="Run project tests.", instructions=original)
    context = Context(
        compaction=Compaction(
            trigger=lambda state: False,
            keep_last_steps=1,
            summarizer=ExtractiveSummarizer(),
            max_summary_tokens=32,
        )
    )
    app = Agent(
        model=ScriptedModel([call("load_skill", name="testing"), "noise " * 1000]),
        plugins=[Skills(skill)],
        context=context,
    )
    async with app.session() as session:
        await session.run("Run tests")
        assert await session.compact() is not None
        assert session.state().plugin_values[LOADED_SKILLS]["testing"] == original
        state = session.state()
    changed = Skill(
        name="testing", description="Changed description.", instructions="Changed source."
    )
    skills_10 = Skills(changed)
    resumed_model = ScriptedModel(["used original instructions"])
    async with Agent(
        model=resumed_model,
        plugins=[skills_10],
    ).session(state=state) as restored:
        assert restored.state().plugin_values[LOADED_SKILLS]["testing"] == original
        await restored.run("Use the loaded testing skill")
        assert any(original in message.text for message in resumed_model.requests[0].messages)
        assert all(
            "Changed source." not in message.text for message in resumed_model.requests[0].messages
        )


async def test_runtime_mount_adds_the_catalog_to_the_system_prompt_until_unmount():
    async with Agent(model=ScriptedModel([]), instructions="Fixed rules.").session() as session:
        skills = Skills(Skill(name="notes", description="Write notes.", instructions="Be concise."))
        async with session.mount(skills):
            prompt = await session.prompt.render()
            assert prompt.startswith("Fixed rules.\n\n") and "Write notes." in prompt
            (entry,) = session.scope[SkillCatalog].entries
            assert entry.info.name == "notes"
        assert own_tools(session.scope[ToolRegistry].definitions) == ()
        assert session.scope[SkillCatalog].entries == ()
        assert await session.prompt.render() == "Fixed rules."
        assert not session.state().plugin_values


async def test_discovery_is_not_recursive_and_resource_output_is_complete(tmp_path):
    root = folder(tmp_path / "nested")
    text = "Full reference material.\n" * 2000
    (root / "reference.md").write_text(text, encoding="utf-8", newline="")
    skills = Skills(tmp_path)
    async with Agent(
        model=ScriptedModel([]),
        plugins=[skills],
    ).session() as session:
        assert session.scope[SkillCatalog].entries == ()
    model = ScriptedModel([call("read_skill_file", name="pdf-forms", path="reference.md"), "read"])
    skills_12 = Skills(Skill.from_dir(root))
    spill_13 = ToolOutputPreview(threshold_tokens=1)
    async with Agent(
        model=model, plugins=[skills_12, spill_13], context=Context(max_tool_output_chars=256)
    ).session() as session:
        result = (await session.run("Read the reference")).tool_calls[0][1]
        assert result.text == text and result.spill is None and result.truncation is None


async def test_reloading_after_compaction_updates_the_retained_body_even_with_result_notes(
    tmp_path,
):
    root = folder(tmp_path, body="Original instructions.")
    model = ScriptedModel([call("load_skill", name="pdf-forms"), "noise " * 1000])
    skills = Skills(Skill.from_dir(root))
    async with Agent(
        model=model,
        plugins=[
            skills,
            Rules([when(tool=SkillTools.load_skill).note("Follow the complete instructions.")]),
        ],
        context=Context(
            compaction=Compaction(
                trigger=lambda state: False,
                keep_last_steps=1,
                summarizer=ExtractiveSummarizer(),
                max_summary_tokens=32,
            )
        ),
    ).session() as session:
        await session.run("Load")
        assert await session.compact() is not None
        assert session.state().plugin_values[LOADED_SKILLS]["pdf-forms"] == "Original instructions."
        folder(tmp_path, body="Fresh instructions.")
        model.responses.extend([call("load_skill", name="pdf-forms"), "updated"])
        await session.run("Reload")
        assert session.state().plugin_values[LOADED_SKILLS]["pdf-forms"] == "Fresh instructions."


async def test_yaml_python_tags_are_rejected_as_configuration_errors(tmp_path):
    root = folder(tmp_path, extra="metadata: !!python/tuple [one, two]\n")
    with pytest.raises(ConfigError, match=r"SKILL.md"):
        skills = Skills(Skill.from_dir(root))
        async with Agent(
            model=ScriptedModel([]),
            plugins=[skills],
        ).session():
            pass


async def test_multiline_yaml_scalars_do_not_close_frontmatter_at_an_indented_separator(tmp_path):
    root = folder(tmp_path, description="|\n  Before\n  ---\n  After", body="Instructions.")
    skills = Skills(Skill.from_dir(root))
    async with Agent(
        model=ScriptedModel([]),
        plugins=[skills],
    ).session() as session:
        assert session.scope[SkillCatalog].entries[0].info.description == "Before\n---\nAfter\n"
        loaded = await execute(session, "load_skill", name="pdf-forms")
        assert json.loads(loaded.text)["instructions"] == "Instructions."
