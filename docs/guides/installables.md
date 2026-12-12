# Install sandbox CLIs on demand

An [extension](extensions.md) or an ordinary plugin can ship a skill and
declare the commands it needs. The application opts in with `Installables()`.
Only an explicit `ensure_installable` call runs uv. Loading the plugin, reading
a skill and reopening a conversation leave the sandbox unchanged.

This API lives in `harnessed.experimental` and may change or be removed in any
release. It uses the existing plugin registration and dependency lifecycle.

## Declare a CLI alongside its skill

The following plugin also works as an extension file named `tube.py`.

```python
"""Inspect local video metadata with yt-dlp."""

from typing import override

from harnessed import Plugin, Skill
from harnessed.experimental import UvTool, installables


class Tube(Plugin):
    @installables
    def programs(self) -> list[UvTool]:
        return [UvTool("yt-dlp")]

    @override
    def skills(self) -> list[Skill]:
        return [
            Skill(
                name="tube",
                description="Read video metadata from a saved info JSON file.",
                instructions=(
                    "Call ensure_installable with name yt-dlp. Then use run_command "
                    "with yt-dlp --simulate --load-info-json FILE --print title."
                ),
            )
        ]
```

`@installables` marks a synchronous method that returns a sequence of
`UvTool` values. Choose the method name freely. Use a normalized package name
such as `yt-dlp` with lowercase ASCII letters, digits and single hyphens.
For an exact numeric release use `UvTool("ruff", version="0.17.6")`.
Paths, URLs, flags, extras and version ranges are rejected.

## Configure the application

This example uses an application-provided Linux image containing Python 3.12+,
uv and the required wheels in `/wheels`. The sandbox keeps its default network
isolation. Give uv writable temporary storage and put the executable directory
on the sandbox's `PATH`.

```python
from harnessed import Agent, Approvals
from harnessed.experimental import Installables, UvTool
from harnessed.integrations.docker import DockerSandbox, SandboxLimits, Workspace
from harnessed.plugins import Shell

sandbox = DockerSandbox(
    image="my-python-with-uv:local",
    workspace=Workspace.copy_from("./project"),
    limits=SandboxLimits(tmp_mb=256),
    env={
        "UV_NO_INDEX": "1",
        "UV_FIND_LINKS": "/wheels",
        "UV_TOOL_DIR": "/tmp/tools",
        "UV_TOOL_BIN_DIR": "/tmp/bin",
        "PATH": "/usr/local/bin:/usr/bin:/bin:/tmp/bin",
    },
)
agent = Agent(
    model=model,
    plugins=[sandbox, Shell(), Installables(allow=[UvTool("yt-dlp")]), Tube()],
    approvals=Approvals(ask=[Installables.ensure_installable, Shell.run_command]),
)
```

Use a [responder or approver](approvals.md#respond-to-a-request) with this
policy. The default agent allows all tools. The installer uses the shell service
published by [Sandbox](sandboxes.md), including Docker and Bubblewrap. A
`LocalWorkspace` or a standalone shell backend cannot satisfy this dependency.
`Shell()` separately gives the model a general command runner. Omit it if a
plugin owns the only commands the model should run.

## Discover and install

- `list_installables()` returns the allowed declarations of active plugins as
  name and version pairs. It runs no commands.
- `ensure_installable(name="yt-dlp")` runs [uv tool install](https://docs.astral.sh/uv/concepts/tools/)
  in the sandbox. For a pinned declaration supply the listed version too,
  for example `ensure_installable(name="ruff", version="0.17.6")`.
  The call goes through tool approvals with that exact requirement. Installer
  calls serialize and recheck availability before running uv. Each call lets
  uv check its own environment, so no installation flag survives a fresh sandbox.

`Installables()` accepts all active declarations. `allow=` restricts the catalog
and execution to exact declarations. An empty list denies all, and an unpinned
entry matches only an unpinned declaration. The installer disables uv config
discovery, automatic Python downloads and source builds. The application
controls package sources, network access and storage through the sandbox.
`timeout_seconds` defaults to 120 and is bounded by 600. Sandbox command timeout
and cancellation [close the sandbox](sandboxes.md#approvals-and-cancellation).

Plugins using `@installables` require `Installables` to activate. Identical
requirements share one entry until the last contributor leaves. Different
requirements for the same package conflict at activation. Unloading a plugin
removes its declaration and leaves installed files in the sandbox.

Trusted Python plugins can use `installer = needs(Installables)` and
`await self.installer.ensure_installable("yt-dlp")`. Direct Python calls are
application operations and bypass model tool approvals. The allowlist governs
this installer only. It cannot restrict arbitrary shell commands or isolate
[extension code running on the host](extensions.md#trust-and-approvals).
