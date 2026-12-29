from pathlib import Path

import pytest

from harnessed import Agent, Approvals, Decision, Instructions, SystemPrompt, ToolError
from harnessed.backends import Filesystem, LocalFilesystem
from harnessed.plugins import CustomWorkspace, FileTools, LocalWorkspace, ShellTools
from harnessed.testing import (
    FakeShell,
    InMemoryFilesystem,
    ScriptedModel,
    assert_tool_called,
    call,
    reply,
)

pytest_plugins = ["harnessed.testing.pytest_plugin"]


async def test_fake_shell_records_defaults_for_direct_calls():
    shell = FakeShell({"git status": "clean"})
    result = await shell.run(["git", "status"])
    assert result.stdout == "clean"
    (call_record,) = shell.calls
    assert call_record.cwd == Path()
    assert call_record.timeout_seconds == 30


async def test_scripted_replies_and_fake_shell_keep_process_results_and_arguments():
    shell = FakeShell({"pytest": "1 passed"})
    model = ScriptedModel([call("run_command", argv=["pytest"]), reply("done")])
    result = await Agent(
        model=model,
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[CustomWorkspace(shell=shell), ShellTools()],
    ).run("Test")
    _, output = assert_tool_called(result, "run_command", argv=["pytest"])
    assert output.exit_code == 0 and "1 passed" in output.content
    assert shell.calls[0].argv == ("pytest",)
    assert result.text == "done"
    with pytest.raises(AssertionError, match="observed"):
        assert_tool_called(result, "unexpected")


async def test_in_memory_edits_reject_overlapping_matches():
    files = InMemoryFilesystem({"note.txt": "aaa"})
    with pytest.raises(ToolError, match="exactly one"):
        await files.replace("note.txt", "aa", "-")
    assert await files.read("note.txt") == "aaa"


@pytest.mark.parametrize("memory", [False, True])
async def test_virtual_and_local_filesystems_share_ranges_newlines_and_edit_semantics(
    tmp_path, memory
):
    inmemoryfs = InMemoryFilesystem()
    async with Agent(
        model=ScriptedModel([]),
        plugins=[CustomWorkspace(filesystem=inmemoryfs), FileTools()],
    ).session() as session:
        files = session.scope[Filesystem] if memory else LocalFilesystem(tmp_path)
        text = "ä😀\r\nlast\rline\n"
        await files.write("nested/test.txt", text)
        assert await files.read(Path("nested/test.txt")) == text
        assert await files.read("nested/test.txt", offset=1, limit=4) == text[1:5]
        await files.replace("nested/test.txt", "last", "new")
        assert await files.read(Path("nested/test.txt")) == text.replace("last", "new")
        assert (await files.list("nested"))[0].path == "nested/test.txt"
        assert [path.as_posix() for path in await files.glob("**/*.txt")] == ["nested/test.txt"]
        await files.delete("nested/test.txt")
        assert not await files.exists(Path("nested/test.txt"))
        with pytest.raises(ValueError):
            await files.write("../outside", "no")


async def test_pytest_fixture_replaces_feature_slots_without_duplicate_configuration(
    harnessed_session, tmp_path
):
    filesystem = FileTools()
    shell = ShellTools()
    configured = Agent(
        plugins=[LocalWorkspace(tmp_path), filesystem, shell],
        instructions=SystemPrompt(Instructions(text="Fixed.")),
    )
    virtual_files = InMemoryFilesystem({"note.txt": "virtual"})
    virtual_shell = FakeShell()
    async with harnessed_session(
        configured,
        instructions=SystemPrompt(Instructions(text="Fixed.")),
        script=[call("read_file", path="note.txt"), reply("done")],
        plugins=[CustomWorkspace(filesystem=virtual_files, shell=virtual_shell)],
    ) as session:
        result = await session.run("Read")
        assert assert_tool_called(result, "read_file")[1].content == "virtual"
        assert "Fixed." in await session.prompt.render()
    assert not (tmp_path / "note.txt").exists()
