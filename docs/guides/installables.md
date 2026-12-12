# Install sandbox packages for a plugin

An [extension](extensions.md) or an ordinary plugin can declare its packages
alongside its skills. The application supplies a [sandbox](sandboxes.md) and
chooses when to install them with `Installables` from `harnessed.experimental`.
This feature is experimental and may change or be removed in any release.

## Declare packages alongside a skill

Save this plugin as `tube.py` to load it as an extension, or list `Tube()`
directly in the application.

```python
"""Inspect local video metadata with yt-dlp."""

from typing import override

from harnessed import Plugin, Skill
from harnessed.experimental import AptPackage, Installable, UvTool


class Tube(Plugin):
    @override
    def installables(self) -> list[Installable]:
        return [AptPackage("ffmpeg"), UvTool("yt-dlp")]

    @override
    def skills(self) -> list[Skill]:
        return [
            Skill(
                name="tube",
                description="Read video metadata from a saved info JSON file.",
                instructions=(
                    "Use run_command with yt-dlp --simulate --load-info-json FILE --print title."
                ),
            )
        ]
```

Like `skills()`, `installables()` is synchronous and derives declarations from
plugin configuration. Overriding it adds a dependency on the installation
service. Reading a skill never runs an installer.

## Choose an installation policy

| Policy | When a plugin activates |
| --- | --- |
| `Installables()` or `mode=InstallMode.ON_DEMAND` | Publish allowed requirements. The model calls `ensure_installable` when needed. |
| `mode=InstallMode.ON_MOUNT` | Validate the whole declaration, then prepare packages in order before the plugin's `setup()`, tools and skills become available. |

**Choosing `ON_MOUNT` authorizes installation during activation.** These calls
run without a separate model tool approval, including when a saved session
restores extensions. Use an allowlist to restrict what the installer prepares.
Use `ON_DEMAND` for per-call [tool approvals](approvals.md).

This example uses a pre-pulled application image with Python 3.12+, uv,
Debian's ffmpeg package and the required Python wheels in `/wheels`. The
sandbox keeps its default network isolation and read-only root filesystem.

```python
from harnessed import Agent, Approvals
from harnessed.experimental import Installables, InstallMode
from harnessed.integrations.docker import DockerSandbox, SandboxLimits, Workspace
from harnessed.plugins import Shell

sandbox = DockerSandbox(
    image="my-media-tools:local",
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
installer = Installables(
    mode=InstallMode.ON_MOUNT,
    allow=[AptPackage("ffmpeg"), UvTool("yt-dlp")],
)
agent = Agent(
    model=model,
    plugins=[sandbox, Shell(), installer, Tube()],
    approvals=Approvals(ask=[Shell.run_command, Installables.ensure_installable]),
)
```

Use a [responder or approver](approvals.md#respond-to-a-request) with this
policy. The default agent allows all tools. For dynamic loading, replace
`Tube()` with `Extensions("./extensions")` from `harnessed.experimental` and
put `tube.py` in that host directory. The model can call `load_extension("tube")`
and use the plugin at the next step.

## Package managers

| Declaration | Behavior and prerequisites |
| --- | --- |
| `UvTool("yt-dlp")` | [uv tool install](https://docs.astral.sh/uv/concepts/tools/) checks the sandbox's uv environment. Only wheels are supported. Config discovery and Python downloads are disabled. Use a normalized package name and an optional numeric release. |
| `NpmTool("@org/cli", "1.2.3")` | Check [global packages](https://docs.npmjs.com/cli/v11/commands/npm-ls/) and [install](https://docs.npmjs.com/cli/v11/commands/npm-install/) missing or mismatched releases with scripts, audit and funding messages disabled. Use lowercase names and optional exact three-part versions. Supply npm, an existing writable global prefix with its library directory and the prefix's bin directory on `PATH`. |
| `AptPackage("ffmpeg")` | Check [dpkg status](https://manpages.debian.org/bookworm/dpkg/dpkg-query.1.en.html) first. Missing or mismatched packages use [apt-get install](https://manpages.debian.org/bookworm/apt/apt-get.8.en.html) without removals or recommended packages. Use simple lowercase names with digits or internal hyphens and an optional exact Debian version. |

The built-in Docker and Bubblewrap sandboxes have read-only system files.
**Include system packages in the image or rootfs.** Installing missing apt
packages requires a custom sandbox with writable package state, suitable
permissions and configured package indexes. The installer never elevates
privileges or enables networking. A local workspace cannot provide the required
sandbox shell. The separate `Shell()` plugin gives the model a general command
runner and is optional for installation.

## Discovery, approvals and lifetime

- `list_installables()` returns the manager, name and version of each allowed
  requirement from active plugins. Listing runs no commands.
- `ensure_installable(name="yt-dlp")` defaults to manager `"uv"`. For other
  managers and pinned packages copy all listed fields, for example
  `ensure_installable(manager="npm", name="@org/cli", version="1.2.3")`.
  Calls serialize and recheck availability before executing.
- `allow=None` accepts all declared recipes. `allow=[]` permits none. A match
  requires the same recipe type, manager, name and version. The installer runs
  the application's matching recipe. A denied requirement is hidden on demand
  and fails activation in automatic mode.
- Identical requirements share an entry. Conflicting versions within one
  manager fail activation. Unloading the last contributor removes the entry.
  Files already installed stay in the sandbox, including those installed before
  a later failure. A new sandbox starts with a fresh catalog and applies the
  configured policy again.
- An automatic installation error fails the mount. `load_extension` reports the
  cause to the model. The extension publishes no skills or tools. Fix the
  declaration or sandbox and try loading again.

## Provide another package manager

Implement the `Installable` protocol with an immutable recipe. The supplied
`InstallCommand` runs an argument vector in the sandbox workspace and returns
stdout. A nonzero exit raises `ToolError`. Pass `absent_code=1` when a probe
uses exit code 1 for a missing package and should return empty text instead.

```python
from dataclasses import dataclass

from harnessed.experimental import InstallCommand


@dataclass(frozen=True)
class VendorTool:
    name: str
    version: str | None = None
    manager = "vendor"

    async def ensure(self, run: InstallCommand) -> None:
        package = self.name if self.version is None else f"{self.name}@{self.version}"
        await run(["vendor", "ensure", "--", package])
```

Here the application supplies an idempotent `vendor ensure` command. Return
`VendorTool("analyze")` from `installables()` just like a built-in recipe.
The default timeout is 120 seconds per requirement, configurable up to 600
with `Installables(timeout_seconds=...)`. An enclosing tool call such as
`load_extension` still has its own deadline. Sandbox command timeout or cancellation
[closes the sandbox](sandboxes.md#approvals-and-cancellation).

Trusted plugins can use `installer = needs(Installables)` and
`await self.installer.ensure_installable("yt-dlp")`. Direct Python calls bypass
model tool approvals. Recipes and [extension code](extensions.md#trust-and-approvals)
execute in the host process. Only commands sent through the supplied runner
execute inside the sandbox. The allowlist governs this installer alone.
