import json
import sys
from pathlib import Path

import pytest

from harnessed import Agent, ApprovalRules, Approvals, Decision
from harnessed.experimental import ExtensionAction, Extensions
from harnessed.models import ModelRequest, Role, to_dict
from harnessed.plugins import CustomWorkspace, FileTools, LocalWorkspace
from harnessed.sessions import SessionState
from harnessed.testing import InMemoryFilesystem, ScriptedModel, call

WORD_COUNT = '''from harnessed import Plugin, tool


class WordCount(Plugin):
    def instructions(self) -> str:
        return "Count words with word_count."

    @tool(readonly=True)
    async def word_count(self, text: str) -> int:
        """Count the words in a text."""
        return len(text.split())
'''

CHAR_COUNT = WORD_COUNT.replace("len(text.split())", "len(text)").replace(
    "Count words with word_count.", "word_count now counts characters."
)

FAILING_SETUP = """
    async def setup(self, scope) -> None:
        raise RuntimeError("no backend")
"""

MANIFEST = "harnessed.extensions"


def tool_results(request: ModelRequest) -> list[str]:
    return [message.text for message in request.messages if message.type is Role.TOOL]


def extension_modules() -> set[str]:
    return {name for name in sys.modules if name.startswith("_harnessed_extension_")}


def agent(model: ScriptedModel, root: Path, **options) -> Agent:
    return Agent(
        model=model,
        instructions="Role.",
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[LocalWorkspace(root=root), FileTools(), Extensions(root / "extensions")],
        **options,
    )


def isolated_agent(model: ScriptedModel, library: Path, workspace: InMemoryFilesystem) -> Agent:
    return Agent(
        model=model,
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[Extensions(library), CustomWorkspace(filesystem=workspace), FileTools()],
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

        assert "word_count" not in [tool.name for tool in requests[1].tools]
        assert "New tools from the next step on: word_count." in tool_results(requests[2])[-1]
        assert "word_count" in [tool.name for tool in requests[2].tools]
        assert requests[2].messages[-1].text == (
            "Instructions from 'WordCount':\n\nCount words with word_count."
        )
        assert tool_results(requests[3])[-1] == "3"

        assert "New tools from the next step on: word_count." in tool_results(requests[5])[-1]
        assert requests[5].messages[-1].text == (
            "These instructions from 'WordCount' replace the earlier ones:\n\n"
            "word_count now counts characters."
        )
        assert tool_results(requests[6])[-1] == "13"
        assert '"loaded": true' in tool_results(requests[7])[-1]

        assert "word_count" not in [tool.name for tool in requests[8].tools]
        assert requests[8].messages[-1].text == (
            "The instructions from 'WordCount' no longer apply."
        )
        assert {request.messages[0].text for request in requests} == {base}
        assert tool_results(requests[9])[-1] == "Unknown tool: word_count"
        assert session.state().plugin_values[MANIFEST] == ()
    assert extension_modules() == before


async def test_explicit_reload_activates_transitive_local_imports(tmp_path):
    directory = tmp_path / "extensions"
    directory.mkdir()
    package = directory / "counter_logic"
    package.mkdir()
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
        plugins=[Extensions(directory)],
    )
    before = extension_modules()
    async with app.session() as session:
        await session.run("Load it")
        initial = session.state().plugin_values[MANIFEST]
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


@pytest.mark.parametrize(
    ("source", "cause"),
    [
        pytest.param(CHAR_COUNT + FAILING_SETUP, "RuntimeError: no backend", id="setup"),
        pytest.param(
            CHAR_COUNT.replace("async def word_count", "async def read_file"),
            "'read_file' is already registered",
            id="tool-name",
        ),
    ],
)
async def test_a_version_that_cannot_be_mounted_brings_the_previous_one_back(
    tmp_path, source, cause
):
    before = extension_modules()
    model = ScriptedModel(
        [
            call("write_file", path="extensions/counting.py", text=WORD_COUNT),
            call("load_extension", name="counting"),
            call("write_file", path="extensions/counting.py", text=source),
            call("load_extension", name="counting"),
            call("word_count", text="still works"),
            call("write_file", path="extensions/counting.py", text=CHAR_COUNT),
            call("load_extension", name="counting"),
            call("word_count", text="still works"),
            "done",
        ]
    )
    async with agent(model, tmp_path).session() as session:
        await session.run("Replace the extension")
        failure = tool_results(model.requests[4])[-1]
        assert failure.startswith("Extension 'counting' could not be mounted; version ")
        assert "is loaded again" in failure and cause in failure
        instructions = [m.text for m in model.requests[4].messages if m.type is Role.SYSTEM][1:]
        assert instructions == ["Instructions from 'WordCount':\n\nCount words with word_count."]
        assert tool_results(model.requests[5])[-1] == "2"
        assert tool_results(model.requests[8])[-1] == "11"
    assert extension_modules() == before


async def test_a_previous_version_that_cannot_return_is_listed_with_its_failure(tmp_path):
    once = (
        WORD_COUNT
        + """
    async def setup(self, scope) -> None:
        from pathlib import Path

        marker = Path(__file__).with_name("marker")
        if marker.exists():
            raise RuntimeError("only once")
        marker.touch()
"""
    )
    model = ScriptedModel(
        [
            call("write_file", path="extensions/counting.py", text=once),
            call("load_extension", name="counting"),
            call("write_file", path="extensions/counting.py", text=CHAR_COUNT + FAILING_SETUP),
            call("load_extension", name="counting"),
            call("list_extensions"),
            call("unload_extension", name="counting"),
            "done",
        ]
    )
    async with agent(model, tmp_path).session() as session:
        await session.run("Replace the extension")
        assert "could not be mounted again:\n" in tool_results(model.requests[4])[-1]
        (status,) = json.loads(tool_results(model.requests[5])[-1])
        assert not status["loaded"]
        assert "RuntimeError: only once" in status["failure"]
        assert "word_count" not in session.tools
        assert session.state().plugin_values[MANIFEST] == ()


async def test_an_isolated_workspace_shares_loaded_extensions_through_the_host(tmp_path):
    counting = "from ._counts import count\n" + WORD_COUNT.replace("len(text.split())", "count()")
    broken = counting.replace("from ._counts", "from ._missing")
    source = ".harnessed/extensions/counting.py"
    helper = ".harnessed/extensions/_counts.py"
    workspace = InMemoryFilesystem()
    model = ScriptedModel(
        [
            call("write_file", path=helper, text="def count(): return 7\n"),
            call("write_file", path=source, text=counting),
            call("write_file", path=".harnessed/extensions/draft.py", text=WORD_COUNT),
            call("load_extension", name="counting"),
            call("word_count", text="ignored"),
            call("write_file", path=source, text=broken),
            call("load_extension", name="counting"),
            "loaded",
        ]
    )
    app = isolated_agent(model, tmp_path / "library", workspace)
    async with app.session() as session:
        assert ".harnessed/extensions" in await session.prompt.render()
        await session.run("Extend yourself")
        assert tool_results(model.requests[5])[-1] == "7"
        failure = tool_results(model.requests[7])[-1]
        assert f'File "{source}", line 1' in failure
        assert failure.endswith("ModuleNotFoundError: No module named '_missing'")
        state = session.state()
    stored = {path.name: path.read_text("utf-8") for path in (tmp_path / "library").iterdir()}
    assert stored == {"counting.py": counting, "_counts.py": "def count(): return 7\n"}

    replacement = InMemoryFilesystem({source: broken})
    model.responses.extend([call("word_count", text="ignored"), call("list_extensions"), "used"])
    reopened = isolated_agent(model, tmp_path / "library", replacement)
    async with reopened.session(state=state) as session:
        await session.run("Use it")
        assert tool_results(model.requests[-2])[-1] == "7"
        (status,) = json.loads(tool_results(model.requests[-1])[-1])
        assert status["loaded"] and status["path"] == source
    assert replacement.files == {source: broken, helper: "def count(): return 7\n"}


async def test_a_read_only_workspace_still_restores_extensions(tmp_path):
    class ReadOnly(InMemoryFilesystem):
        async def write(self, path, text):
            raise PermissionError("read-only workspace")

    (tmp_path / "counting.py").write_text(WORD_COUNT, encoding="utf-8")
    state = SessionState(plugin_values={MANIFEST: [{"name": "counting", "version": "0" * 12}]})
    app = isolated_agent(ScriptedModel([]), tmp_path, ReadOnly())
    async with app.session(state=state) as session:
        assert "word_count" in session.tools


async def test_reopening_restores_extensions_and_reports_those_that_no_longer_load(tmp_path):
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
    remembered = state.plugin_values[MANIFEST]
    assert [record["name"] for record in remembered] == ["counting", "other"]
    assert all(len(record["version"]) == 12 for record in remembered)

    (directory / "other.py").write_text("raise RuntimeError('gone')\n", encoding="utf-8")
    async with configured.session(state=state) as restored:
        assert "word_count" in restored.tools and "other_count" not in restored.tools
        prompt = await restored.prompt.render()
        assert prompt.endswith("Count words with word_count.")
        assert (await restored.run("Use it")).text == "restored"
        assert tool_results(model.requests[-1])[-1] == "3"
        assert restored.state().plugin_values[MANIFEST] == remembered
        model.responses.extend(
            [call("list_extensions"), call("unload_extension", name="other"), "removed"]
        )
        await restored.run("Clean up")
        _, other = json.loads(tool_results(model.requests[-2])[-1])
        assert not other["loaded"] and "RuntimeError: gone" in other["failure"]
        (kept,) = restored.state().plugin_values[MANIFEST]
        assert kept["name"] == "counting"


async def test_loading_is_gated_by_its_approval_action(tmp_path):
    (tmp_path / "extensions").mkdir()
    (tmp_path / "extensions" / "counting.py").write_text(WORD_COUNT, encoding="utf-8")
    model = ScriptedModel([call("load_extension", name="counting"), "denied"])
    approvals = Approvals(default=Decision.ALLOW, rules=ApprovalRules(deny=[ExtensionAction.LOAD]))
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
                "failure": None,
            },
            {
                "name": "counting",
                "path": (directory / "counting.py").as_posix(),
                "loaded": False,
                "version": None,
                "description": "Count the words in a text.",
                "failure": None,
            },
            {
                "name": "undescribed",
                "path": (directory / "undescribed.py").as_posix(),
                "loaded": False,
                "version": None,
                "description": None,
                "failure": None,
            },
        ]
        assert "word_count" not in session.tools
        model.responses.extend([call("read_file", path=listing[1]["path"]), "read"])
        await session.run("Read the counting extension")
        assert tool_results(model.requests[-1])[-1] == described
