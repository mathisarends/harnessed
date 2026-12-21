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
from harnessed.experimental import Installable


class Tube(Plugin):
    @override
    def installables(self) -> list[Installable]:
        return [Installable.apt("ffmpeg"), Installable.uv("yt-dlp")]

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
| `Installables()` or `Installables(on_mount=False)` | Publish allowed requirements. The model calls `ensure_installable` when needed. |
| `Installables(on_mount=True)` | Validate the whole declaration, then prepare packages in order before the plugin's `setup()`, tools and skills become available. |

**Choosing `on_mount=True` authorizes installation during activation.** These calls
run without a separate model tool approval, including when a saved session
restores extensions. Use an allowlist to restrict what the installer prepares.
Use `Installables()` for per-call [tool approvals](approvals.md).

This example uses a pre-pulled application image with Python 3.12+, uv,
Debian's ffmpeg package and the required Python wheels in `/wheels`. The
sandbox keeps its default network isolation and read-only root filesystem.

```python
from harnessed import Agent, ApprovalRules, Approvals
from harnessed.experimental import Installable, Installables
from harnessed.integrations.docker import DockerSandbox
from harnessed.integrations.sandbox import SandboxLimits, Workspace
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
    on_mount=True,
    allow=[Installable.apt("ffmpeg"), Installable.uv("yt-dlp")],
)
agent = Agent(
    model=model,
    plugins=[sandbox, Shell(), installer, Tube()],
    approvals=Approvals(
        rules=ApprovalRules(ask=[Shell.run_command, Installables.ensure_installable])
    ),
)
```

Use a [responder or approver](approvals.md#respond-to-a-request) with this
policy. The default agent allows all tools. For dynamic loading, replace
`Tube()` with `Extensions("./extensions")` from `harnessed.experimental` and
put `tube.py` in that host directory. The model can call `load_extension("tube")`
and use the plugin at the next step.

## Choose an Installable factory

| Declaration | Behavior and prerequisites |
| --- | --- |
| `Installable.uv("yt-dlp")` | [uv tool install](https://docs.astral.sh/uv/concepts/tools/) checks the sandbox's uv environment. Only wheels are supported. Config discovery and Python downloads are disabled. Use a normalized package name and an optional numeric release. |
| `Installable.npm("@org/cli", "1.2.3")` | Check [global packages](https://docs.npmjs.com/cli/v11/commands/npm-ls/) and [install](https://docs.npmjs.com/cli/v11/commands/npm-install/) missing or mismatched releases with scripts, audit and funding messages disabled. Use lowercase names and optional exact three-part versions. Supply npm, an existing writable global prefix with its library directory and the prefix's bin directory on `PATH`. |
| `Installable.apt("ffmpeg")` | Check [dpkg status](https://manpages.debian.org/bookworm/dpkg/dpkg-query.1.en.html) first. Missing or mismatched packages use [apt-get install](https://manpages.debian.org/bookworm/apt/apt-get.8.en.html) without removals or recommended packages. Use simple lowercase names with digits or internal hyphens and an optional exact Debian version. |
| `Installable.pip("pandas", "2.2.3")` | Install [wheels only](https://pip.pypa.io/en/stable/cli/pip_install/#cmdoption-only-binary) into the sandbox's `python3` environment. Supply a writable environment with pip. Python package names and versions follow the same rules as `uv`. |
| `Installable.go("example.com/cli@v1.0.0")` | [Go install](https://go.dev/ref/mod#go-install) takes one import path. Omit the suffix for `@latest`. Put the writable Go binary directory on `PATH`. |
| `Installable.cargo("ripgrep", "14.1.1")` | [Cargo install](https://doc.rust-lang.org/cargo/commands/cargo-install.html) takes a crate name and an optional exact three-part version. Supply the Rust toolchain, linker and writable install root. |
| `Installable.require("git")` | Check the sandbox PATH without running the command or installing anything. A missing command fails the check. |
| `Installable.bundled("bin/extract")` | Copy one executable shipped beside the plugin into the sandbox. |
| `Installable.binary(url=url, sha256=digest)` | Fetch one executable inside the sandbox over HTTPS. Supply a 64-digit hexadecimal SHA-256 digest. |
| `Installable.custom("analyze", ensure=install_analyzer)` | Supply a trusted [async callback](#provide-another-package-manager). |

Go and Cargo can build third-party code. Provide the required toolchain and
a package cache or explicitly configured network access in the sandbox. The
installer invokes the manager again on each explicit ensure. Pin versions for
repeatable requests.

The built-in Docker and Bubblewrap sandboxes have read-only system files.
**Include system packages in the image or rootfs.** Installing missing apt
packages requires a custom sandbox with writable package state, suitable
permissions and configured package indexes. The installer never elevates
privileges or enables networking. A local workspace cannot provide the required
sandbox shell. The separate `Shell()` plugin gives the model a general command
runner and is optional for installation.

## Ship or download an executable

Use `bundled` for a plugin-owned script with a shebang or a native executable.
A relative path resolves beside the Python module defining the plugin. The
installer snapshots the file at activation, even for on-demand use. It rejects
traversal, relative symlinks that escape the module directory, empty files and
files larger than 16 MiB. Use an absolute file path in an application allowlist
to pin the approved contents. Remount the plugin to pick up a file change.

Use `binary` for a direct HTTPS download of a single executable. The sandbox
needs network access unless the expected file is already installed. Supply a
URL without credentials. Both factories take an optional `name=` to override
the filename. The installer uses the SHA-256 digest as the catalog version,
verifies the file before replacing the destination and sets executable
permissions. A failed verification preserves the previous file.

For both factories put the sandbox's `$HOME/.local/bin` on its `PATH` and
make it writable. For the built-in sandboxes the default home is `/tmp`, so
add `/tmp/.local/bin`. Both factories and `require` use `python3` in the sandbox.

## Discovery, approvals and lifetime

- `list_installables()` returns the manager, name and version of each allowed
  requirement from active plugins. Listing runs no commands.
- `ensure_installable(name="yt-dlp")` defaults to manager `"uv"`. For other
  managers and pinned packages copy all listed fields, for example
  `ensure_installable(manager="npm", name="@org/cli", version="1.2.3")`.
  Calls serialize and recheck availability before executing.
- `allow=None` accepts all declared recipes. `allow=[]` permits none. A match
  requires the same manager, name and version, plus the same URL for downloads.
  For custom callbacks the installer runs the application's approved implementation.
  A denied requirement is hidden on demand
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

Pass an idempotent async callback to `Installable.custom`. Its `Installable.Run`
argument runs an argument vector in the sandbox workspace and returns stdout.
A nonzero exit raises `ToolError`. Pass `absent_code=1` when a probe uses exit
code 1 for a missing package and should return empty text instead.

```python
from harnessed.experimental import Installable


async def install_analyzer(run: Installable.Run) -> None:
    if not await run(["vendor", "which", "analyze"], absent_code=1):
        await run(["vendor", "install", "analyze"])


analyzer = Installable.custom("analyze", ensure=install_analyzer)
```

Return `analyzer` from `installables()` like any other requirement.
The default timeout is 120 seconds per requirement, configurable up to 600
with `Installables(timeout_seconds=...)`. An enclosing tool call such as
`load_extension` still has its own deadline. Sandbox command timeout or cancellation
[closes the sandbox](sandboxes.md#approvals-and-cancellation).

Trusted plugins can use `installer = needs(Installables)` and
`await self.installer.ensure_installable("yt-dlp")`. Direct Python calls bypass
model tool approvals. Recipes and [extension code](extensions.md#trust-and-approvals)
execute in the host process. Only commands sent through the supplied runner
execute inside the sandbox. The allowlist governs this installer alone.
