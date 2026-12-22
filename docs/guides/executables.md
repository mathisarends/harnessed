# Bring command-line programs

A plugin names the commands it needs in its workspace with `executables()`:

```python
from typing import override

from harnessed import Executable, Plugin, Skill


class Tube(Plugin):
    @override
    def executables(self) -> list[Executable]:
        return [
            Executable("yt-dlp", install="uv tool install yt-dlp"),
            Executable("ffmpeg"),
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

Every command is checked before `setup()`. What happens to a missing one depends on
the workspace:

| Workspace | A missing command |
| --- | --- |
| [Sandbox](sandboxes.md) | The `install` line runs with `sh`, then the command is checked again. |
| `LocalWorkspace` or `CustomWorkspace` | `ExecutableError` names the `install` line. The SDK never installs on the host. |

The plugin does not start while a command is missing. `ffmpeg` above has no install
line, so it must be part of the image. System packages belong there too, because a
sandbox cannot change its root filesystem.

An install line is an ordinary shell command that puts a program on `PATH`. In a
sandbox, `$HOME/.local/bin` is on `PATH`, and uv, npm, Go and Cargo install there:

```python
Executable("prettier", install="npm install --global prettier@3.5.3")
Executable("rg", install="cargo install ripgrep")
Executable(
    "jq",
    install=(
        "mkdir -p ~/.local/bin && curl -fsSLo ~/.local/bin/jq https://example.com/jq "
        '&& echo "<sha256>  $HOME/.local/bin/jq" | sha256sum -c && chmod +x ~/.local/bin/jq'
    ),
)
```

The image supplies the package manager, and downloads need
[network access](sandboxes.md#workspaces-networking-and-limits). Listing the plugin
authorizes its install lines; they run without a tool approval. The lines of one
plugin share nine minutes.

A session runs a line again only when the plugin is replaced by one with a different
line, such as a newer version. Each new sandbox, including the one of a reopened
session, starts over. Two active plugins with different lines for one command raise
`PluginConflict`.
