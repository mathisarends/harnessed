# harnessed

[![PyPI version](https://img.shields.io/pypi/v/harnessed?style=for-the-badge&logo=pypi&logoColor=white&color=3776AB)](https://pypi.org/project/harnessed/)
[![Python versions](https://img.shields.io/pypi/pyversions/harnessed?style=for-the-badge&logo=python&logoColor=white&color=3776AB)](https://pypi.org/project/harnessed/)
[![CI status](https://img.shields.io/github/actions/workflow/status/mathisarends/harnessed/tests.yaml?branch=main&style=for-the-badge&logo=githubactions&logoColor=white&label=CI)](https://github.com/mathisarends/harnessed/actions/workflows/tests.yaml)
[![License: MIT](https://img.shields.io/badge/license-MIT-22c55e?style=for-the-badge)](https://github.com/mathisarends/harnessed/blob/main/LICENSE)
[![Status: Alpha](https://img.shields.io/badge/status-alpha-f59e0b?style=for-the-badge)](https://github.com/mathisarends/harnessed/blob/main/docs/releases.md)

A composable Python agent SDK in which everything is a plugin.

Inspired by [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness),
the agent itself is a small loop around a model. Every capability is a plugin you
list explicitly, and the built-in plugins use the same public API as yours.
A plugin keeps its tools, instructions and event hooks together and reaches other
plugins through typed services, on a dependency-injection kernel inspired by
[Cordis](https://github.com/cordiverse/cordis).

Python **3.12-3.15**, Pydantic v2. Optional provider integrations use PydanticAI's
Direct API.

## Build an agent

```bash
uv add "harnessed[openai]"
```

```python
import asyncio

from harnessed import Agent, Plugin, hook, tool
from harnessed.events import ToolCallFinishedEvent


class Calculator(Plugin):
    def instructions(self) -> str:
        return "Use add for arithmetic instead of calculating mentally."

    @tool(readonly=True)
    async def add(self, a: int, b: int) -> int:
        """Add two integers."""
        return a + b

    @hook(ToolCallFinishedEvent)
    def on_result(self, event: ToolCallFinishedEvent) -> None:
        print(f"{event.call.name}: {event.result.status}")


calculator = Calculator()
agent = Agent(
    model="deepseek:deepseek-chat",  # DEEPSEEK_API_KEY
    plugins=[calculator],
    instructions="You are a helpful assistant. Keep answers concise.",
)


async def main() -> None:
    result = await agent.run("What is 19 + 23?")
    print(result.text)


asyncio.run(main())
```

One plugin colocates the tool, its model-facing instructions and its event hook.
`@tool` derives the input schema from Python types and the description from the
docstring. `@hook` observes the selected event type across the session.

Tools run by default; restrict or review them with
[approvals](https://github.com/mathisarends/harnessed/blob/main/docs/guides/approvals.md).
`agent.run()` opens a session for one turn; use `agent.session()` when several turns
should share a conversation. To choose another provider or set generation options, see
[models](https://github.com/mathisarends/harnessed/blob/main/docs/guides/models.md#choose-a-model).

## Everything is a plugin

### Compose a coding agent from parts

A coding agent is a list of plugins. Removing a line removes its tools, instructions
and hooks:

```python
from harnessed import Agent, Approvals
from harnessed.plugins import (
    Filesystem,
    LocalWorkspace,
    Shell,
    ShellAction,
    Skills,
    ToolOutputPreview,
)

coder = Agent(
    model="deepseek:deepseek-chat",
    instructions="You are a careful coding agent.",
    plugins=[
        LocalWorkspace(root="."),  # where files and commands live
        Filesystem(),  # read_file, write_file, edit, grep, ...
        Shell(),  # run_command
        Skills(".agents/skills"),  # SKILL.md folders, loaded on demand
        ToolOutputPreview(),  # store large tool output, show the model a preview
    ],
    approvals=Approvals(ask=[ShellAction.EXECUTE]),
)
```

[MCP servers](https://github.com/mathisarends/harnessed/blob/main/docs/guides/mcp.md) and
[subagents](https://github.com/mathisarends/harnessed/blob/main/docs/guides/subagents.md)
are further lines in the same list. `coder.describe()` shows everything the agent
mounts, including the model and the loop. Those are plugins too: build the whole list
[without `Agent`](https://github.com/mathisarends/harnessed/blob/main/docs/guides/plugins.md#build-the-list-without-agent)
or [write your own loop](https://github.com/mathisarends/harnessed/blob/main/docs/guides/plugins.md#write-your-own-loop).

### Write a plugin with the same seams

Your plugins get the same tools as the built-in ones: `needs()` injects a service
from another plugin, `Inject[ToolContext]` gives a tool its progress channel
without exposing it to the model, and a hook wraps every tool result like
middleware:

```python
from pathlib import Path

from harnessed import Inject, Plugin, ToolContext, hook, needs, tool
from harnessed.filesystem import FilesystemBackend
from harnessed.hooks import Next, ReviewToolResult
from harnessed.models import ToolResult


class LineCounter(Plugin):
    files = needs(FilesystemBackend)  # LocalWorkspace or a sandbox provides it

    @tool(readonly=True)
    async def count_lines(self, path: str, call: Inject[ToolContext]) -> int:
        """Count the lines in a workspace file."""
        await call.progress(f"Reading {path}")
        return len((await self.files.read(Path(path))).splitlines())

    @hook(ReviewToolResult)
    async def explain_errors(self, event: ReviewToolResult, next_: Next[ToolResult]) -> ToolResult:
        result = await next_()
        if result.is_error:
            return result.with_note("Check the path with list_dir before retrying.")
        return result
```

The model sees `count_lines(path: str)`. The plugin starts when its backend is
available, follows a replaced backend, and releases everything it registered when
the session closes.

### Declare CLI dependencies alongside skills

A plugin can declare the command-line tools its skills need. The same
`installables()` method works for plugins loaded at runtime through
[`Extensions`](https://github.com/mathisarends/harnessed/blob/main/docs/guides/extensions.md).
The application chooses which packages to allow and when to install them with
the experimental [`Installables`](https://github.com/mathisarends/harnessed/blob/main/docs/guides/installables.md) plugin.

```python
from typing import override

from harnessed import Plugin, Skill
from harnessed.experimental import Installable, Installables


class Tube(Plugin):
    @override
    def installables(self) -> list[Installable]:
        return [Installable.uv("yt-dlp")]

    @override
    def skills(self) -> list[Skill]:
        return [
            Skill(
                name="tube",
                description="Read the title from a saved video metadata file.",
                instructions="Run yt-dlp --simulate --load-info-json FILE --print title via run_command.",
            )
        ]


installer = Installables(on_mount=True, allow=[Installable.uv("yt-dlp")])
```

Use `plugins=[sandbox, Shell(), installer, Tube()]` with a
[sandbox](https://github.com/mathisarends/harnessed/blob/main/docs/guides/sandboxes.md)
that has uv, access to the wheel and a writable tool directory on `PATH`.
`Shell()` gives the model `run_command`. The installer uses the separate
`SANDBOX_SHELL` binding from `harnessed.shell`, which `LocalWorkspace` cannot supply.

- **On mount** (`on_mount=True`) prepares allowed packages before
  `setup()`, including on restore, without a separate tool approval. If installation
  fails, the plugin's tools and skills stay unavailable.
- **On demand** (`on_mount=False`) is the default for `Installables()`.
  The model calls `list_installables()` to discover each package's manager, name
  and version, then `ensure_installable(name="yt-dlp")`
  under the application's approval policy.

| What the plugin needs | Declare it with `Installable` |
| --- | --- |
| Python CLI or importable library | `Installable.uv("yt-dlp")` or `Installable.pip("pandas")` |
| npm or Debian package | `Installable.npm("prettier", "3.5.3")` or `Installable.apt("ffmpeg")` |
| Go or Rust CLI | `Installable.go("example.com/cli@v1.0.0")` or `Installable.cargo("ripgrep")` |
| Executable shipped with the plugin | `Installable.bundled("bin/extract")` |
| Download with a pinned digest | `Installable.binary(url=url, sha256=digest)` |
| Command already on the sandbox PATH | `Installable.require("git")` |
| Another installer | `Installable.custom("analyze", ensure=install_analyzer)` |

## Explore the SDK

Read the [documentation on GitHub](https://github.com/mathisarends/harnessed/blob/main/docs/index.md).

| Task | Guide |
| --- | --- |
| Configure providers and generation settings | [Models](https://github.com/mathisarends/harnessed/blob/main/docs/guides/models.md) |
| Compose plugins, inject services or mount temporary tools | [Plugins](https://github.com/mathisarends/harnessed/blob/main/docs/guides/plugins.md) |
| Define tools, deadlines and policies | [Tools](https://github.com/mathisarends/harnessed/blob/main/docs/guides/tools.md) |
| Keep and restore conversations | [Sessions](https://github.com/mathisarends/harnessed/blob/main/docs/guides/sessions.md) |
| Stream events and cancel runs | [Streaming](https://github.com/mathisarends/harnessed/blob/main/docs/guides/streaming.md) |
| Validate typed answers | [Structured output](https://github.com/mathisarends/harnessed/blob/main/docs/guides/structured-output.md) |
| Test without credentials | [Testing](https://github.com/mathisarends/harnessed/blob/main/docs/guides/testing.md) |
| Connect MCP servers | [MCP](https://github.com/mathisarends/harnessed/blob/main/docs/guides/mcp.md) |
| Delegate tasks | [Subagents](https://github.com/mathisarends/harnessed/blob/main/docs/guides/subagents.md) |
| Isolate tool execution | [Sandboxes](https://github.com/mathisarends/harnessed/blob/main/docs/guides/sandboxes.md) |
| Bundle CLI requirements with a plugin | [Installables](https://github.com/mathisarends/harnessed/blob/main/docs/guides/installables.md) |
| Trace agent runs | [Tracing](https://github.com/mathisarends/harnessed/blob/main/docs/guides/tracing.md) |

The [SDK reference](https://github.com/mathisarends/harnessed/blob/main/docs/reference/sdk.md)
covers the public API; [executable examples](https://github.com/mathisarends/harnessed/blob/main/docs/guides/examples.md)
show complete offline compositions. Importing `harnessed.kernel` initializes
the SDK and loads Pydantic.

Harnessed 0.x is alpha software. Read the
[compatibility policy](https://github.com/mathisarends/harnessed/blob/main/docs/releases.md)
and [changelog](https://github.com/mathisarends/harnessed/blob/main/CHANGELOG.md)
before upgrading. For contributions and release checks, see
[development](https://github.com/mathisarends/harnessed/blob/main/docs/contributing/development.md).

Released under the [MIT License](https://github.com/mathisarends/harnessed/blob/main/LICENSE).
