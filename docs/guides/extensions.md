# Extensions

`Extensions` lets an agent write a plugin, load it into its own running session,
replace it with a better version and remove it again. Each extension is one
Python file in a directory you choose. The model writes the file with its normal
file tools and controls it with three tools that never change.

`Extensions` is experimental. It is imported from `harnessed.experimental`, and
its API, tools and stored session value may change or be removed in any release;
see the [compatibility policy](../releases.md#compatibility-policy).

Extension code, including the Python files it imports, runs with your
application's privileges. Read [trust and approvals](#trust-and-approvals) first.

```python
from pathlib import Path

from harnessed import Agent
from harnessed.experimental import Extensions
from harnessed.plugins import Filesystem, LocalWorkspace

root = Path.cwd()
agent = Agent(
    model="deepseek:deepseek-chat",
    plugins=[
        LocalWorkspace(root=root),
        Filesystem(),
        Extensions(root / ".harnessed" / "extensions"),
    ],
)
```

The directory is created when a session opens. With `LocalWorkspace`, place it
inside the workspace so the file tools can write there. `Extensions` adds a
section to the system prompt that tells the model the directory, the rules below
and a minimal example.

## The three tools

| Tool | Effect |
| --- | --- |
| `load_extension(name)` | Import `<name>.py`, mount its plugin and report the tools it added. Loading a loaded name replaces that version. |
| `unload_extension(name)` | Remove the extension with its tools, hooks, services and instructions. |
| `list_extensions()` | Return each extension's name, source path, description, load status, loaded version and the reason if it could not be restored. |

A name is the file name without `.py`: lowercase letters, digits and underscores,
starting with a letter. A name cannot address a file outside the directory.

You can ship plugins in the directory. The agent finds them with
`list_extensions()`, reads or edits them at the returned `path` and passes the
`name` to `load_extension`.

## What the model writes

An extension file is an ordinary plugin and uses the same public API as yours:

```python
"""Count the words in a text."""

from typing import override

from harnessed import Plugin, tool


class WordCount(Plugin):
    @override
    def instructions(self) -> str:
        return "Use word_count instead of counting words yourself."

    @tool(readonly=True, description="Count the words in a text.")
    async def word_count(self, text: str) -> int:
        return len(text.split())
```

A file must define exactly one `Plugin` subclass whose constructor takes no
arguments. It may declare tools, hooks, `needs`, `PluginState`,
[custom events](events.md#declare-application-events) and `setup` or `teardown`.
Loading a new version releases the event tags of the old one, so the new version
can declare them again.

An extension can [declare sandbox packages](installables.md) alongside its
skills by overriding `installables()`. With `Installables()` the model requests
each installation. With `Installables(on_mount=True)` loading or
restoring the extension prepares its packages before setup, without another
tool approval. Both modes require a sandbox.

## What loading does

A loaded extension is mounted like any other plugin. Its tools reach the model
with the next step of the running turn, and its instructions apply until it is
unloaded; see
[instructions of runtime mounts](context.md#instructions-of-runtime-mounts).

Call `load_extension(name)` after editing the plugin or a Python module it
imports. Saving a file leaves the running version active until that call. The
reported version is a twelve-digit SHA-256 prefix covering the entry file and
the local Python sources reachable through its import statements. Loading
unchanged content does nothing. Loading changed content swaps the versions, and
state declared with `PluginState` starts fresh. Use a
[session value](plugins.md#session-values) for facts that must survive a reload.

For example, `counting.py` can use `from ._counts import count` to import a
sibling file. Each load captures transitive imports from the extension directory
and imports inside functions. A tool that first imports a helper after a file
edit still sees the revision captured by its session.

Everything outside the directory, including your application's code, the SDK and
installed packages, uses ordinary Python imports. Computed module names passed to
`importlib.import_module` and data files opened by the plugin are outside the
version hash.

A failure returns its cause to the model as the tool result, with the traceback
lines that lie in the extension file:

| Failure | What stays loaded |
| --- | --- |
| The file cannot be read, has a syntax error, raises on import or breaks a rule above | The previously loaded version |
| `setup` raises, or a tool name is already taken | The previous version, mounted again with fresh `PluginState` |

A first load that fails leaves nothing under that name. `load_extension` may take
ten minutes, so `setup` can prepare what the plugin needs.

## In a sandbox

A [sandbox](sandboxes.md) keeps the model's files away from the host, but plugins
run in your process. The model therefore writes to `.harnessed/extensions` in the
sandbox workspace, and `load_extension` reads the files from there:

```python
from harnessed import Agent
from harnessed.experimental import Extensions
from harnessed.integrations.docker import DockerSandbox
from harnessed.integrations.sandbox import Workspace
from harnessed.plugins import Filesystem

agent = Agent(
    model="deepseek:deepseek-chat",
    plugins=[
        DockerSandbox(image="agent:latest", workspace=Workspace.copy_from(".")),
        Filesystem(),
        Extensions(".harnessed/extensions"),
    ],
)
```

The directory you pass stays on the host. It receives an extension and the Python
files it imports once they are loaded, so drafts and broken versions stay in the
sandbox. A new sandbox starts with the host's files, except where its workspace
already has a file of that name. Deleting a file in the sandbox keeps the host's
copy. A `CustomWorkspace` with its own filesystem works the same way.

## Reopening a session

The session remembers its loaded extensions in the session value
`harnessed.extensions`. Opening the stored session with an agent that includes
`Extensions` loads them again from the directory, in their current content. An
extension that no longer loads stays remembered: the session opens without it, logs
a warning and tries again the next time. `list_extensions` returns the reason as
`failure`, and `unload_extension` forgets it. Child sessions start without
extensions.

## Files from earlier sessions

A new session starts with nothing loaded, but the files earlier sessions wrote
stay in the directory. `list_extensions` returns each file with the first line of
its module docstring as `description`, so the model can choose what to load
without opening every file. Listing never runs extension code.

## Prompt caches

Loading, replacing or unloading an extension that contributes tools changes the
tool catalog, so the provider processes the next request anew. Instructions alone
are [appended to the conversation](context.md#instructions-of-runtime-mounts) and
keep the [cached prefix](prompt-caching.md).

## Trust and approvals

Extension code runs inside your process with your application's privileges. It
is not sandboxed: the [sandbox integrations](sandboxes.md) isolate shell and file
tools, not plugin code. With `Extensions`, code written in a sandbox reaches the
host through `load_extension`. A blocking call inside an extension blocks the
event loop.
Enable `Extensions` only where you would let the model run arbitrary code.

`ExtensionAction` provides approval keys for the tools. Asking on
`ExtensionAction.LOAD` gates calls to `load_extension`. Reopening a session
restores remembered extensions directly from the current files without a new
approval, even if their contents have changed.

```python
from harnessed import Agent, ApprovalRules, Approvals, Decision
from harnessed.experimental import ExtensionAction, Extensions

agent = Agent(
    model="deepseek:deepseek-chat",
    approvals=Approvals(default=Decision.ALLOW, rules=ApprovalRules(ask=[ExtensionAction.LOAD])),
    plugins=[Extensions(".harnessed/extensions")],
)
```

Run `uv run python -m examples.applications.24_extensions` for an offline example
that writes, loads, replaces and unloads an extension.
