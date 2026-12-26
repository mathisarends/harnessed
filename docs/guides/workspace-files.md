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

Declare contributors when constructing the agent. Each synchronous `workspace()`
runs after `setup()` with dependencies bound. The sandbox waits for all contributors
regardless of plugin order. Keep contributors independent of the sandbox's shell,
filesystem and executable installer. An explicit `workspace=` selects a separate
source and cannot accept contributions.

The sandbox takes one snapshot at startup. If a service changes and a contributor
restarts, the sandbox keeps its files and running commands. Open a new session to
refresh the inputs. Use `export()` before closing to keep selected results.

`Text`, `Json`, `JsonLines` and `Blob` accept values or zero-argument synchronous
callbacks. Harnessed evaluates callbacks in a worker thread. `Blob(attachment.open)`
reads and closes a binary stream during startup. Set timeouts on remote reads.
`LocalDirectory(path)` uses the exclusions of `Workspace.copy_from`.

Pass `JsonLines(rows)` a collection or use `JsonLines(lambda: iter(rows))` to
produce fresh rows per mount. If you pass a one-shot iterator directly, the node
keeps its encoded bytes in memory after the first successful write. Reusing that
node replays the same bytes across mounts and sessions. Use a callback for
changing data or to retry an interrupted read.

Authorize data in the application before exposing it. Harnessed removes the
temporary host directory after the backend copies it during `start()`.
Each copy counts toward the [limits](sandboxes.md#workspaces-networking-and-limits)
for the whole tree.
