# Files from plugins

Omit `workspace=` to start a [sandbox](sandboxes.md) with a fresh, writable
snapshot. Each plugin can contribute a tree. A directory can be reused under
any name. With no contributions the sandbox starts empty.

This example uses a pre-pulled Docker image and needs no model credentials.

```python
import asyncio
from pathlib import Path
from typing import override

from harnessed import Agent, Plugin, needs
from harnessed.integrations.docker import DockerSandbox
from harnessed.plugins import FileTools, ShellTools
from harnessed.testing import ScriptedModel
from harnessed.workspace import Blob, Directory, JsonLines, Mount, Scratch


class Catalog(Plugin, provides=True):
    def candidates(self):
        return [{"title": "North"}, {"title": "South"}]


class ResearchFiles(Directory):
    def __init__(self, catalog: Catalog):
        super().__init__(Mount("tracks.jsonl", JsonLines(catalog.candidates)))


class ProjectFiles(Plugin):
    catalog = needs(Catalog)

    @override
    def workspace(self) -> Directory:
        return Directory(
            Mount("research", ResearchFiles(self.catalog)),
            Mount("sample.bin", Blob(b"\x00\xff")),
            Mount("scratch", Scratch()),
        )


async def main():
    sandbox = DockerSandbox(image="python:3.12-slim")
    agent = Agent(
        model=ScriptedModel([]),
        plugins=[Catalog(), ProjectFiles(), sandbox, ShellTools(), FileTools()],
    )
    async with agent.session() as session:
        box = session.plugin(sandbox)
        print(await box.filesystem.read(Path("research/tracks.jsonl")))


asyncio.run(main())
```

Each `Mount(name, source)` adds one child. Use single names without path
separators. The example creates `research/tracks.jsonl`, `sample.bin` and an
empty `scratch/`. Plugins share one root. Duplicate paths raise
`harnessed.errors.WorkspaceConflict` before file callbacks run, even when both
entries are directories. Group related files under a single parent mount.

## Sources and lifetime

The synchronous `workspace()` runs after the plugin's `setup()` with dependencies
bound. The sandbox waits for all contributors regardless of plugin order.
Keep contributors independent of the sandbox services they populate, including
the executable installer. Declare contributions when constructing the agent.
An explicit `workspace=` selects a separate source and cannot accept contributions.

`Text`, `Json`, `JsonLines` and `Blob` accept values or zero-argument synchronous
callbacks. Harnessed evaluates file callbacks in a worker thread. Supply an
iterable of rows for JSON Lines and bytes or an opener returning a binary
stream for a blob. For example, `Blob(attachment.open)` reads and closes the
stream during startup. Set timeouts on remote reads. `LocalDirectory(path)`
copies a local tree with the same exclusions as `Workspace.copy_from`.

Authorize data in the application before exposing it. Harnessed removes the
temporary host directory after the backend copies it during `start()`.
[Copy limits](sandboxes.md#workspaces-networking-and-limits) apply to the
whole tree. Changes stay in the sandbox until it closes. Use `export()` to
keep selected results. Reopen the session to refresh the snapshot.
