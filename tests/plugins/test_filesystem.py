import json
import os
from pathlib import Path

import pytest

from harnessed import Agent, Approvals, Decision
from harnessed.backends import LocalFilesystem
from harnessed.models import ModelChunk, ToolCall, ToolStatus
from harnessed.plugins import FileTools, LocalWorkspace
from harnessed.testing import ScriptedModel
from harnessed.tools import ToolError, ToolRegistry


async def test_binary_reads_preserve_bytes_and_apply_byte_limits(tmp_path):
    data = b"\xff\x00" + "ä😀".encode()
    (tmp_path / "binary.bin").write_bytes(data)
    filesystem = LocalFilesystem(tmp_path)
    assert await filesystem.read_bytes(Path("binary.bin")) == data
    assert await filesystem.read_bytes(Path("binary.bin"), limit=3) == data[:3]
    assert await filesystem.read_bytes(Path("binary.bin"), limit=0) == b""
    with pytest.raises(ValueError, match="non-negative"):
        await filesystem.read_bytes(Path("binary.bin"), limit=-1)


async def test_ranged_reads_never_read_the_entire_file(tmp_path, monkeypatch):
    content = "ä😀abc" * 40_000
    path = tmp_path / "large.txt"
    path.write_text(content, encoding="utf-8")
    original_open = Path.open
    reads = []

    class BoundedReader:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            self.stream.__enter__()
            return self

        def __exit__(self, *exc):
            return self.stream.__exit__(*exc)

        def read(self, size=-1):
            assert 0 <= size <= 65_536
            reads.append(size)
            return self.stream.read(size)

    def bounded_open(self, *args, **kwargs):
        return BoundedReader(original_open(self, *args, **kwargs))

    monkeypatch.setattr(Path, "open", bounded_open)
    result = await LocalFilesystem(tmp_path).read(Path("large.txt"), offset=100_001, limit=11)
    assert result == content[100_001:100_012]
    assert reads == [65_536, 34_465, 11]


async def test_edit_rejects_overlapping_blank_lines_without_changing_the_file(tmp_path):
    path = tmp_path / "example.txt"
    path.write_bytes(b"head\n\n\nend")
    app = Agent(model=ScriptedModel([]), plugins=[LocalWorkspace(tmp_path), FileTools()])
    async with app.session() as session:
        call = ToolCall("edit", {"path": path.name, "old": "\n\n", "new": "-"})
        result = await session.scope[ToolRegistry].execute(call)
    assert result.status is ToolStatus.ERROR
    assert "found 2 or more" in result.text
    assert path.read_bytes() == b"head\n\n\nend"


async def test_edits_are_unambiguous_and_failed_atomic_replace_preserves_original(
    tmp_path, monkeypatch
):
    fs = LocalFilesystem(tmp_path)
    path = Path("example.txt")
    await fs.write(path, "one one")
    with pytest.raises(ToolError, match="found 2"):
        await fs.replace(path, "one", "two")
    assert await fs.read(path) == "one one"

    def fail_replace(*args):
        raise OSError("Disk rejected replace")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(OSError, match="Disk rejected"):
        await fs.write(path, "lost")
    assert await fs.read(path) == "one one"
    assert list(tmp_path.iterdir()) == [tmp_path / path]


async def test_filesystem_plugin_schema_bounds_search_notices_and_safe_approvals(tmp_path):
    (tmp_path / "large.txt").write_text("match\n" + "x" * 200_001, encoding="utf-8")
    (tmp_path / "other.txt").write_text("match", encoding="utf-8")
    filesystem = FileTools()
    app = Agent(
        model=ScriptedModel([]),
        plugins=[LocalWorkspace(root=tmp_path), filesystem],
    )
    async with app.session() as session:
        registry = session.scope[ToolRegistry]
        schemas = {definition.name: definition.parameters for definition in registry.definitions}
        assert schemas["read_file"]["properties"]["offset"]["minimum"] == 0
        assert schemas["read_file"]["properties"]["limit"]["maximum"] == 16_000
        page = await registry.execute(
            ToolCall("read_file", {"path": "large.txt", "offset": 1, "limit": 3})
        )
        assert page.content.startswith("atc") and "offset=4, limit=3" in page.content
        matches = await registry.execute(ToolCall("glob", {"pattern": "*.txt", "limit": 1}))
        assert json.loads(matches.content)["truncated"] is True
        search = await registry.execute(ToolCall("grep", {"query": "match"}))
        assert "only the first 200000 characters" in search.content
        assert registry.is_readonly("read_file") and registry.is_readonly("grep")
        assert not registry.is_readonly("edit")

    model = ScriptedModel(
        [
            [ModelChunk(tool_call=ToolCall("write_file", {"path": "denied.txt", "text": "no"}))],
            "blocked",
        ]
    )
    filesystem_2 = FileTools()
    result = await Agent(
        model=model,
        approvals=Approvals(default=Decision.ASK),
        plugins=[LocalWorkspace(root=tmp_path), filesystem_2],
    ).run("Write")
    assert result.tool_calls[0][1].status == ToolStatus.UNAVAILABLE
    assert not (tmp_path / "denied.txt").exists()
