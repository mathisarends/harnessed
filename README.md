# harnessed

[![PyPI version](https://img.shields.io/pypi/v/harnessed?style=for-the-badge&logo=pypi&logoColor=white&color=3776AB)](https://pypi.org/project/harnessed/)
[![Python versions](https://img.shields.io/pypi/pyversions/harnessed?style=for-the-badge&logo=python&logoColor=white&color=3776AB)](https://pypi.org/project/harnessed/)
[![CI status](https://img.shields.io/github/actions/workflow/status/mathisarends/harnessed/tests.yaml?branch=main&style=for-the-badge&logo=githubactions&logoColor=white&label=CI)](https://github.com/mathisarends/harnessed/actions/workflows/tests.yaml)
[![License: MIT](https://img.shields.io/badge/license-MIT-22c55e?style=for-the-badge)](https://github.com/mathisarends/harnessed/blob/main/LICENSE)
[![Status: Alpha](https://img.shields.io/badge/status-alpha-f59e0b?style=for-the-badge)](https://github.com/mathisarends/harnessed/blob/main/docs/releases.md)

A composable Python agent SDK in which everything is a plugin.

Inspired by [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness),
the agent is a small loop around a model. Every capability is a plugin you
list explicitly, and the built-in plugins use the same public API as yours.
Plugins reach each other through typed services, on a dependency-injection kernel
inspired by [Cordis](https://github.com/cordiverse/cordis).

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

    @tool(description="Add two integers.", readonly=True)
    async def add(self, a: int, b: int) -> int:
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

One plugin keeps the tool, its instructions and its event hook together. `@tool`
derives the input schema from Python types.

Tools run by default; restrict or review them with
[approvals](https://github.com/mathisarends/harnessed/blob/main/docs/guides/approvals.md).
Use `agent.session()` when several turns share a conversation.

## Everything is a plugin

### Compose a coding agent from parts

The `skills` extra loads skills from disk. `.agents/skills/` must exist in your
working directory.

```bash
uv add "harnessed[openai,skills]"
```

A coding agent is a list of plugins. Removing a line removes its tools, instructions
and hooks:

```python
from harnessed import Agent, ApprovalRules, Approvals
from harnessed.plugins import (
    FileTools,
    LocalWorkspace,
    ShellAction,
    ShellTools,
    Skills,
    ToolOutputPreview,
)

coder = Agent(
    model="deepseek:deepseek-chat",
    instructions="You are a careful coding agent.",
    plugins=[
        LocalWorkspace(root="."),  # where files and commands live
        FileTools(),  # read_file, write_file, edit, grep, ...
        ShellTools(),  # run_command
        Skills(".agents/skills"),  # SKILL.md folders, loaded on demand
        ToolOutputPreview(),  # store large tool output, show the model a preview
    ],
    approvals=Approvals(rules=ApprovalRules(ask=[ShellAction.EXECUTE])),
)
```

`coder.describe()` shows the model, loop and plugins the agent uses. Use `loop=` to
[run your own loop](https://github.com/mathisarends/harnessed/blob/main/docs/guides/plugins.md#write-your-own-loop).

### Write a plugin with the same seams

`needs()` injects a service from another plugin, `Inject[ToolContext]` gives a tool
its progress channel without exposing it to the model, and a hook wraps every tool
result:

```python
from harnessed import Inject, Plugin, ToolContext, hook, needs, tool
from harnessed.backends import Filesystem
from harnessed.hooks import Next, ReviewToolResult
from harnessed.models import ToolResult


class LineCounter(Plugin):
    files = needs(Filesystem)  # LocalWorkspace or a sandbox provides it

    @tool(description="Count the lines in a workspace file.", readonly=True)
    async def count_lines(self, path: str, call: Inject[ToolContext]) -> int:
        await call.progress(f"Reading {path}")
        text = await self.files.read(path)
        return len(text.splitlines())

    @hook(ReviewToolResult)
    async def explain_errors(self, event: ReviewToolResult, next_: Next[ToolResult]) -> ToolResult:
        result = await next_()
        if result.is_error:
            return result.with_note("Check the path with list_dir before retrying.")
        return result
```

The plugin starts when its backend is available, follows a replaced backend, and
releases everything it registered when the session closes.

### Bring command-line programs with a plugin

A plugin can name the commands its skills and tools need, and how to install them:

```python
from typing import override

from harnessed import Executable, Plugin, Skill


class Tube(Plugin):
    @override
    def executables(self) -> list[Executable]:
        return [
            Executable("yt-dlp", install="uv tool install yt-dlp"),
            Executable("ffmpeg"),  # no install line: must be in the image
        ]

    @override
    def skills(self) -> list[Skill]:
        return [
            Skill(
                name="tube",
                description="Read the title of an online video.",
                instructions="Run yt-dlp --simulate --print title URL via run_command.",
            )
        ]
```

In a sandbox, Harnessed
[runs the install line](https://github.com/mathisarends/harnessed/blob/main/docs/guides/executables.md)
if the command is missing. On your own machine it installs nothing and tells you
the line to run.

With the experimental
[`Extensions`](https://github.com/mathisarends/harnessed/blob/main/docs/guides/extensions.md)
plugin, the agent writes plugins and loads them into its running session:

```python
from harnessed import Agent
from harnessed.experimental import Extensions
from harnessed.plugins import DockerSandbox, FileTools, ShellTools
from harnessed.sandbox import NetworkAccess, Workspace

agent = Agent(
    model="deepseek:deepseek-chat",
    plugins=[
        DockerSandbox(
            image="ghcr.io/astral-sh/uv:python3.12-bookworm-slim",
            workspace=Workspace.copy_from("."),
            network=NetworkAccess.ENABLED,
        ),
        ShellTools(),
        FileTools(),
        Extensions(".harnessed/extensions"),
    ],
)
```

## Explore the SDK

Read the [documentation on GitHub](https://github.com/mathisarends/harnessed/blob/main/docs/index.md).

| Task | Guide |
| --- | --- |
| Configure providers and generation settings | [Models](https://github.com/mathisarends/harnessed/blob/main/docs/guides/models.md) |
| Compose plugins and inject services | [Plugins](https://github.com/mathisarends/harnessed/blob/main/docs/guides/plugins.md) |
| Define tools, deadlines and policies | [Tools](https://github.com/mathisarends/harnessed/blob/main/docs/guides/tools.md) |
| Keep and restore conversations | [Sessions](https://github.com/mathisarends/harnessed/blob/main/docs/guides/sessions.md) |
| Stream events and cancel runs | [Streaming](https://github.com/mathisarends/harnessed/blob/main/docs/guides/streaming.md) |
| Validate typed answers | [Structured output](https://github.com/mathisarends/harnessed/blob/main/docs/guides/structured-output.md) |
| Test without credentials | [Testing](https://github.com/mathisarends/harnessed/blob/main/docs/guides/testing.md) |
| Connect MCP servers | [MCP](https://github.com/mathisarends/harnessed/blob/main/docs/guides/mcp.md) |
| Delegate tasks | [Subagents](https://github.com/mathisarends/harnessed/blob/main/docs/guides/subagents.md) |
| Isolate tool execution | [Sandboxes](https://github.com/mathisarends/harnessed/blob/main/docs/guides/sandboxes.md) |
| Trace agent runs | [Tracing](https://github.com/mathisarends/harnessed/blob/main/docs/guides/tracing.md) |

The [SDK reference](https://github.com/mathisarends/harnessed/blob/main/docs/reference/sdk.md)
covers the public API. Importing `harnessed.kernel` initializes the SDK and
loads Pydantic.

Harnessed 0.x is alpha software. Read the
[compatibility policy](https://github.com/mathisarends/harnessed/blob/main/docs/releases.md)
and [changelog](https://github.com/mathisarends/harnessed/blob/main/CHANGELOG.md)
before upgrading.

[Development](https://github.com/mathisarends/harnessed/blob/main/docs/contributing/development.md) ·
[MIT License](https://github.com/mathisarends/harnessed/blob/main/LICENSE)
