# Extensions

`Extensions` lets an agent write a plugin, load it into its own running session,
replace it with a better version and remove it again. Each extension is one
Python file in a directory you choose. The model writes the file with its normal
file tools and controls it with three tools that never change.

`Extensions` is experimental. It is imported from `harnessed.experimental`, and
its API, tools and stored session value may change or be removed in any release;
see the [compatibility policy](../releases.md#compatibility-policy).

Enable `Extensions` only for code you trust to run with the host application's
privileges. This includes the Python files an extension imports. Reopening a
saved session loads its remembered extensions from the current files without a
new approval, even if those files have changed.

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

The directory is created when a session opens. Place it inside the workspace so
the file tools can write there. `Extensions` adds a section to the system prompt
that tells the model the directory, the rules below and a minimal example.

## The three tools

| Tool | Effect |
| --- | --- |
| `load_extension(name)` | Import `<name>.py`, mount its plugin and report the tools it added. Loading a loaded name replaces that version. |
| `unload_extension(name)` | Remove the extension with its tools, hooks, services and instructions. |
| `list_extensions()` | Return each extension's name, absolute source path, description, load status and loaded version. |

A name is the file name without `.py`: lowercase letters, digits and underscores,
starting with a letter. A name cannot address a file outside the directory.

You can ship a plugin such as `notes.py` in the configured extension directory.
In a fresh session the agent can discover it with `list_extensions()`, use the
returned `path` with the local file tools to read or edit it, and pass its
`name` (`"notes"`) to `load_extension` to activate or reload it.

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
sibling file. To include project code such as `src/myapp/counts.py`, configure
`Extensions(directory, source_roots=[root / "src"])` and use
`from myapp.counts import count`. The loader searches the extension directory
first, followed by those roots in order. Each load captures transitive imports
and imports inside functions. A tool that first imports a helper after a file
edit still sees the revision captured by its session.

Choose source roots for code the extension can load as a private copy. Keep
host-owned service types and other modules that require shared Python identities
on the application's ordinary import path. The SDK, standard library, and
dependencies outside the selected roots use ordinary Python imports. Computed
module names passed to `importlib.import_module` and data files opened by the
plugin are outside the version hash.

A failure returns its cause to the model as the tool result, with the traceback
lines that lie in the extension file:

| Failure | What stays loaded |
| --- | --- |
| The file cannot be read, has a syntax error, raises on import or breaks a rule above | The previously loaded version |
| `setup` raises, or a tool name is already taken | Nothing under that name |

## Reopening a session

The session remembers its loaded extensions in the session value
`harnessed.extensions`. Opening the stored session with an agent that includes
`Extensions` loads them again from the directory, in their current content. An
extension that no longer loads is dropped with a logged warning, and the session
opens without it. Child sessions start without extensions.

## Files from earlier sessions

A new session starts with nothing loaded, but the files earlier sessions wrote
stay in the directory. `list_extensions` returns each file with the first line of
its module docstring as `description`, so the model can choose what to load
without opening every file. The description is read from the file's text; listing
never runs extension code. A file without a docstring, or one that does not
parse, is listed with no description.

## Prompt caches

Loading, replacing or unloading an extension that contributes tools changes the
tool catalog, so the provider processes the next request anew. Instructions alone
are [appended to the conversation](context.md#instructions-of-runtime-mounts) and
keep the [cached prefix](prompt-caching.md). A [subagent](subagents.md) can try candidates in its own
session before the parent loads the finished version.

## Trust and approvals

Extension code runs inside your process with your application's privileges. It
is not sandboxed: the [sandbox integrations](sandboxes.md) isolate shell and file
tools, not plugin code. A blocking call inside an extension blocks the event loop.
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
