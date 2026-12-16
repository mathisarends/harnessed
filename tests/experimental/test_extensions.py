import json
import sys
from pathlib import Path

import pytest

from harnessed import Agent, Approvals, Decision
from harnessed.experimental import ExtensionAction, Extensions
from harnessed.experimental.extensions import ExtensionRecord
from harnessed.models import ModelRequest, Role
from harnessed.models.values import to_dict
from harnessed.plugins import Filesystem, LocalWorkspace
from harnessed.testing import ScriptedModel, call

WORD_COUNT = '''from harnessed import Plugin, tool


class WordCount(Plugin):
    def instructions(self) -> str:
        return "Count words with word_count."

    @tool(readonly=True)
    async def word_count(self, text: str) -> int:
        """Count the words in a text."""
        return len(text.split())
'''

# The second version counts characters, so a reload is visible in the tool's result.
CHAR_COUNT = WORD_COUNT.replace("len(text.split())", "len(text)").replace(
    "Count words with word_count.", "word_count now counts characters."
)

FAILING_SETUP = """
    async def setup(self, scope) -> None:
        raise RuntimeError("no backend")
"""

MANIFEST = "harnessed.extensions"


def tool_results(request: ModelRequest) -> list[str]:
    return [message.text for message in request.messages if message.role is Role.TOOL]


def extension_modules() -> set[str]:
    return {name for name in sys.modules if name.startswith("_harnessed_extension_")}


def agent(model: ScriptedModel, root: Path, **options) -> Agent:
    return Agent(
        model=model,
        instructions="Role.",
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[LocalWorkspace(root=root), Filesystem(), Extensions(root / "extensions")],
        **options,
    )


async def test_agent_writes_loads_uses_replaces_and_unloads_its_own_plugin(tmp_path):
    before = extension_modules()
    model = ScriptedModel(
        [
            call("write_file", path="extensions/counting.py", text=WORD_COUNT),
            call("load_extension", name="counting"),
            call("word_count", text="one two three"),
            call("write_file", path="extensions/counting.py", text=CHAR_COUNT),
            call("load_extension", name="counting"),
            call("word_count", text="one two three"),
            call("list_extensions"),
            call("unload_extension", name="counting"),
            call("word_count", text="one two three"),
            "done",
        ]
    )
    async with agent(model, tmp_path).session() as session:
        base = await session.prompt.render()
        assert base.startswith("Role.") and "load_extension" in base
        await session.run("Extend yourself")
        requests = model.requests

        # Loading takes effect at the next step: new tool and instructions together.
        assert "word_count" not in [tool.name for tool in requests[1].tools]
        assert "New tools from the next step on: word_count." in tool_results(requests[2])[-1]
        assert "word_count" in [tool.name for tool in requests[2].tools]
        assert requests[2].messages[0].text == f"{base}\n\nCount words with word_count."
        assert tool_results(requests[3])[-1] == "3"

        # Loading the name again replaces the code and its instructions.
        assert requests[5].messages[0].text == f"{base}\n\nword_count now counts characters."
        assert tool_results(requests[6])[-1] == "13"
        assert '"loaded": true' in tool_results(requests[7])[-1]

        # Unloading removes both; a late call reports an unknown tool.
        assert "word_count" not in [tool.name for tool in requests[8].tools]
        assert requests[8].messages[0].text == base
        assert tool_results(requests[9])[-1] == "Unknown tool: word_count"
        assert session.state().plugin_values[MANIFEST] == ()
    assert extension_modules() == before


async def test_explicit_reload_activates_transitive_local_and_project_imports(tmp_path):
    directory = tmp_path / "extensions"
    directory.mkdir()
    project = tmp_path / "src"
    package = project / "counter_logic"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("from .values import COUNT\n", encoding="utf-8")
    values = package / "values.py"
    values.write_text("COUNT = 1\n", encoding="utf-8")
    sibling = directory / "_counter.py"
    sibling.write_text(
        "import counter_logic.values\nCOUNT = counter_logic.COUNT\n", encoding="utf-8"
    )
    source = WORD_COUNT.replace(
        "return len(text.split())", "from ._counter import COUNT\n        return COUNT"
    )
    (directory / "counting.py").write_text(source, encoding="utf-8")
    load = call("load_extension", name="counting")
    read = call("word_count", text="ignored")
    model = ScriptedModel(
        [load, "ready", read, load, read, "done", load, "done", load, read, "done"]
    )
    app = Agent(
        model=model,
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[Extensions(directory, source_roots=[project])],
    )
    before = extension_modules()
    async with app.session() as session:
        await session.run("Load it")
        initial = session.state().plugin_values[MANIFEST]
        # Same-size edits also precede the first lazy import in the running tool.
        values.write_text("COUNT = 2\n", encoding="utf-8")
        await session.run("Read, activate and read again")
        assert tool_results(model.requests[3])[-1] == "1"
        assert tool_results(model.requests[5])[-1] == "2"
        assert session.state().plugin_values[MANIFEST] != initial

        (directory / "unrelated.py").write_text("raise RuntimeError()\n", encoding="utf-8")
        await session.run("Reload unchanged files")
        assert "already loaded at version" in tool_results(model.requests[7])[-1]

        sibling.write_text(
            "from counter_logic import COUNT as N\nCOUNT = N + 1\n", encoding="utf-8"
        )
        await session.run("Activate the changed sibling")
        assert tool_results(model.requests[-1])[-1] == "3"
    assert extension_modules() == before


async def test_failed_helper_reload_preserves_each_sessions_loaded_imports(tmp_path):
    (tmp_path / "counting.py").write_text(
        "from _counter import count\n" + WORD_COUNT.replace("len(text.split())", "count()"),
        encoding="utf-8",
    )
    helper = tmp_path / "_counter.py"
    helper.write_text("def count(): return 1\n", encoding="utf-8")
    load = call("load_extension", name="counting")
    read = call("word_count", text="ignored")
    first = ScriptedModel([load, "ready", load, read, "done"])
    second = ScriptedModel([load, "ready", read, "done"])
    approvals = Approvals(default=Decision.ALLOW)
    app = Agent(model=first, approvals=approvals, plugins=[Extensions(tmp_path)])
    other = Agent(model=second, approvals=approvals, plugins=[Extensions(tmp_path)])
    before = extension_modules()
    async with app.session() as session, other.session() as concurrent:
        await session.run("Load the first revision")
        helper.write_text("def count(): return 2\n", encoding="utf-8")
        await concurrent.run("Load the second revision")
        initial = session.state().plugin_values[MANIFEST]
        helper.write_text("def count(:\n", encoding="utf-8")
        await session.run("Try the broken revision and read")
        assert "SyntaxError" in tool_results(first.requests[3])[-1]
        assert tool_results(first.requests[-1])[-1] == "1"
        assert session.state().plugin_values[MANIFEST] == initial
        await concurrent.run("Read")
        assert tool_results(second.requests[-1])[-1] == "2"
    assert extension_modules() == before


async def test_an_extension_declares_events_and_its_reload_declares_them_again(tmp_path):
    counting = """from dataclasses import dataclass, field
from typing import Literal

from harnessed import Inject, Plugin, ToolContext, tool
from harnessed.events import RecordedEvent


@dataclass(frozen=True)
class CountedEvent(RecordedEvent):
    words: int
    type: Literal["counting.counted"] = field(default="counting.counted", kw_only=True)


class WordCount(Plugin):
    emits = (CountedEvent,)

    @tool(readonly=True)
    async def word_count(self, text: str, *, ctx: Inject[ToolContext]) -> int:
        \"\"\"Count the words in a text.\"\"\"
        words = len(text.split())
        await ctx.emit(CountedEvent(words))
        return words
"""
    characters = counting.replace("len(text.split())", "len(text)")
    model = ScriptedModel(
        [
            call("write_file", path="extensions/counting.py", text=counting),
            call("load_extension", name="counting"),
            call("word_count", text="one two three"),
            call("write_file", path="extensions/counting.py", text=characters),
            call("load_extension", name="counting"),
            call("word_count", text="one two three"),
            "done",
        ]
    )
    async with agent(model, tmp_path).session() as session:
        result = await session.run("Extend yourself")
    counted = [
        to_dict(event)["words"] for event in result.events if event.type == "counting.counted"
    ]
    # The second version is a new class under the same tag.
    assert counted == [3, 13]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("def broken(:\n", "SyntaxError"),
        ("import missing_extension_dependency\n", "ModuleNotFoundError"),
        ("value = 1\n", "exactly one Plugin subclass; this one defines 0"),
        (WORD_COUNT + "\n\nclass Second(Plugin):\n    pass\n", "this one defines 2"),
        (
            WORD_COUNT.replace(
                "class WordCount(Plugin):", "class WordCount(Plugin):\n    emits = (object,)"
            ),
            "WordCount.emits requires RecordedEvent or TransientEvent classes",
        ),
        (
            WORD_COUNT.replace("async def word_count", "async def read_file"),
            "'read_file' is already registered",
        ),
        (
            WORD_COUNT + FAILING_SETUP,
            "RuntimeError: no backend",
        ),
    ],
)
async def test_a_failing_extension_reports_the_cause_and_leaves_nothing_behind(
    tmp_path, source, expected
):
    before = extension_modules()
    (tmp_path / "extensions").mkdir()
    (tmp_path / "extensions" / "broken.py").write_text(source, encoding="utf-8")
    model = ScriptedModel([call("load_extension", name="broken"), "done"])
    async with agent(model, tmp_path).session() as session:
        tools = session.tools.names
        prompt = await session.prompt.render()
        await session.run("Load it")
        failure = tool_results(model.requests[-1])[-1]
        assert expected in failure
        assert session.tools.names == tools
        assert await session.prompt.render() == prompt
        assert session.state().plugin_values.get(MANIFEST, ()) == ()
    assert extension_modules() == before


async def test_a_failed_import_keeps_the_loaded_version_and_names_the_failing_line(tmp_path):
    broken = WORD_COUNT.replace("return len(text.split())", "return len(text.split()") + "\n"
    model = ScriptedModel(
        [
            call("write_file", path="extensions/counting.py", text=WORD_COUNT),
            call("load_extension", name="counting"),
            call("write_file", path="extensions/counting.py", text=broken),
            call("load_extension", name="counting"),
            call("word_count", text="still works"),
            call("load_extension", name="missing"),
            call("unload_extension", name="missing"),
            "done",
        ]
    )
    async with agent(model, tmp_path).session() as session:
        await session.run("Break the extension")
        failure = tool_results(model.requests[4])[-1]
        assert failure.startswith("Extension 'counting' could not be imported:")
        assert "counting.py" in failure and "line 11" in failure and "SyntaxError" in failure
        assert tool_results(model.requests[5])[-1] == "2"
        assert "Cannot read extension file" in tool_results(model.requests[6])[-1]
        assert tool_results(model.requests[7])[-1] == "Extension 'missing' is not loaded"
        assert "word_count" in session.tools


async def test_reopening_restores_loaded_extensions_and_drops_those_that_no_longer_load(tmp_path):
    directory = tmp_path / "extensions"
    directory.mkdir()
    (directory / "counting.py").write_text(WORD_COUNT, encoding="utf-8")
    (directory / "other.py").write_text(
        WORD_COUNT.replace("word_count", "other_count"), encoding="utf-8"
    )
    model = ScriptedModel(
        [
            call("load_extension", name="counting"),
            call("load_extension", name="other"),
            call("load_extension", name="other"),
            "loaded",
            call("word_count", text="restored after reopening"),
            "restored",
        ]
    )
    configured = agent(model, tmp_path)
    async with configured.session() as session:
        await session.run("Load both")
        assert "already loaded at version" in tool_results(model.requests[3])[-1]
        state = session.state()
    records = [ExtensionRecord.model_validate(item) for item in state.plugin_values[MANIFEST]]
    assert [record.name for record in records] == ["counting", "other"]
    assert all(len(record.version) == 12 for record in records)

    (directory / "other.py").write_text("raise RuntimeError('gone')\n", encoding="utf-8")
    async with configured.session(state=state) as restored:
        assert "word_count" in restored.tools and "other_count" not in restored.tools
        prompt = await restored.prompt.render()
        assert prompt.endswith("Count words with word_count.")
        assert (await restored.run("Use it")).text == "restored"
        assert tool_results(model.requests[-1])[-1] == "3"
        remembered = restored.state().plugin_values[MANIFEST]
        assert [item["name"] for item in remembered] == ["counting"]


async def test_loading_is_gated_by_its_approval_action(tmp_path):
    (tmp_path / "extensions").mkdir()
    (tmp_path / "extensions" / "counting.py").write_text(WORD_COUNT, encoding="utf-8")
    model = ScriptedModel([call("load_extension", name="counting"), "denied"])
    approvals = Approvals(default=Decision.ALLOW, deny=[ExtensionAction.LOAD])
    configured = Agent(
        model=model, approvals=approvals, plugins=[Extensions(tmp_path / "extensions")]
    )
    async with configured.session() as session:
        await session.run("Load it")
        assert "denied" in tool_results(model.requests[-1])[-1].lower()
        assert "word_count" not in session.tools
        assert MANIFEST not in session.state().plugin_values


async def test_extension_names_cannot_leave_the_directory(tmp_path):
    (tmp_path / "outside.py").write_text(WORD_COUNT, encoding="utf-8")
    model = ScriptedModel([call("load_extension", name="../outside"), "rejected"])
    async with agent(model, tmp_path).session() as session:
        await session.run("Escape")
        assert "ValidationError" in tool_results(model.requests[-1])[-1]
        assert "word_count" not in session.tools


async def test_a_new_session_lists_files_of_earlier_sessions_with_their_description(tmp_path):
    directory = tmp_path / "extensions"
    directory.mkdir()
    described = (
        f'"""Count the words in a text.\n\nDetails stay out of the listing.\n"""\n{WORD_COUNT}'
    )
    (directory / "counting.py").write_text(described, encoding="utf-8", newline="\n")
    (directory / "undescribed.py").write_text(WORD_COUNT, encoding="utf-8")
    (directory / "broken.py").write_text("class Broken(:\n", encoding="utf-8")
    model = ScriptedModel([call("list_extensions"), "listed"])
    async with agent(model, tmp_path).session() as session:
        await session.run("What can you load?")
        listing = json.loads(tool_results(model.requests[-1])[-1])
        assert listing == [
            {
                "name": "broken",
                "path": (directory / "broken.py").as_posix(),
                "loaded": False,
                "version": None,
                "description": None,
            },
            {
                "name": "counting",
                "path": (directory / "counting.py").as_posix(),
                "loaded": False,
                "version": None,
                "description": "Count the words in a text.",
            },
            {
                "name": "undescribed",
                "path": (directory / "undescribed.py").as_posix(),
                "loaded": False,
                "version": None,
                "description": None,
            },
        ]
        # Reading a description never runs the file.
        assert "word_count" not in session.tools
        model.responses.extend([call("read_file", path=listing[1]["path"]), "read"])
        await session.run("Read the counting extension")
        assert tool_results(model.requests[-1])[-1] == described
