# Background shell commands

`Shell(background=BackgroundCommands())` lets commands keep running while the agent works on
something else. Alongside `run_command` it adds live output
inspection, piped stdin, completion notifications and process-tree termination.
`Shell()` alone offers `run_command` only.

## Turn it on

```python
from pathlib import Path

from harnessed import Agent
from harnessed.plugins import BackgroundCommands, LocalWorkspace, Shell

workspace = Path("my-project").resolve()
agent = Agent(
    model="openai:gpt-4.1",
    plugins=[
        LocalWorkspace(root=workspace, max_output_bytes=1_048_576),
        Shell(background=BackgroundCommands(timeout_seconds=300, max_commands=8)),
    ],
)

async with agent.session() as session:
    result = await session.run(
        "Start the test suite in the background, inspect the relevant code while "
        "it runs, and use its completion notification to check the result. "
        "If it gets stuck, inspect the output, terminate it and retry."
    )
    print(result.text)
    # Keep this session context open while background work is needed.
    await session.wait_until_idle()
```

`LocalWorkspace` supplies the shell backend. All commands run in the workspace
root by default; set `cwd=` on `Shell` to use a subdirectory.
The normal [approval policy](approvals.md) applies: starting, writing and
terminating commands are mutating tools; reading and listing are readonly. A policy
can name `Shell.run_command` or `ShellAction.EXECUTE` for every launch.

The option is part of the plugin's configuration and holds for its whole mount. To
switch background commands on in an open session, mount the shell there instead of
listing it in `plugins=`:

```python
handle = await session.mount(Shell(background=BackgroundCommands()))
# Later: terminate all jobs owned by this mount and remove its tools.
await handle.aclose()
```

A session has one shell at a time: mounting a second `Shell` raises
`ToolNameConflict`.

## What the agent can do

With background support, `run_command` waits up to `BackgroundCommands.wait_seconds`
(default 10). Quick commands return their exit code and output without a
notification. A longer command returns its current output and a `command_id`.
Use `read_command` to follow the same process. Approval happens once before
launch. A command needs a free background slot even during its initial wait.

The optional tool argument `timeout_seconds` always limits the entire process.
For `run_command`, the default is the configured `BackgroundCommands.timeout_seconds`
if set, otherwise the shell's `timeout_seconds`. Without background support
the command runs until exit or timeout. A timeout includes bounded stdout and
stderr when the backend supplies them.

| Tool | Arguments | Result |
| --- | --- | --- |
| `run_command` | `argv`, optional `timeout_seconds`, `wait_seconds` | Returns a `command_id` immediately with `wait_seconds=0`, or after the initial wait if still running |
| `read_command` | `command_id`, optional `wait_seconds=0` | Repeatable snapshot of state, exit code, stdout, stderr and any launch/timeout error; waits at most 30 seconds when requested |
| `write_command` | `command_id`, `text=""`, `eof=False` | Sends UTF-8 stdin; `eof=True` closes stdin after the supplied text |
| `terminate_command` | `command_id` | Kills the command and descendants, then waits for cleanup; repeated termination is safe |
| `list_commands` | None | Retained IDs, argv, states and exit codes, without output bodies |


```text
run_command(wait_seconds=0, argv=["python", "-m", "pytest"], timeout_seconds=300)
  -> {"command_id": "...", "state": "running", ...}
  ...the agent continues other work...
read_command(command_id="...")
  -> {"state": "running", "stdout": "...", "stderr": "...", ...}
terminate_command(command_id="...")
  -> {"state": "cancelled", ...}
run_command(wait_seconds=0, argv=["python", "-m", "pytest", "tests/test_target.py"], timeout_seconds=120)
  -> a new command_id
```

Commands use argv without shell expansion. Invoke an actual shell explicitly when
needed, such as `["bash", "-lc", "..."]` or `["pwsh", "-Command", "..."]`.
Stdin is a pipe, not a PTY: terminal applications and keyboard control sequences
are not supported. Use `terminate_command`, rather than writing Ctrl-C, to stop a job.
Use `python -u` for live logs.

## Completion and ownership

Each retained background command queues one durable steering input with its ID, state and
exit code. The next agent step receives it; an idle session wakes for a new turn.
A paused session keeps the notification queued until resumed. Read the output
through `read_command`, which uses the normal tool review and output-limit path;
notifications do not insert raw process output into the model's context.
Raw log subscribers can observe the notification as `InboxAddedEvent`.

States are `running`, `exited`, `timed_out`, `cancelled` and `failed`. A nonzero
exit, timeout, cancellation or launch failure retains its bounded output and
returns the corresponding error status. No command is retried automatically.
Cancelling a read or reaching its `wait_seconds` limit leaves the command running.

Jobs belong to one plugin mount in one open session. They survive turn completion,
pause, stop and abort of the agent driver. `terminate_command`, plugin disposal,
backend replacement, `session.aclose()` and leaving the session context clean up
the owned process tree. Keep the session context open for background work;
`agent.run(...)` closes its temporary session when that run returns.
`wait_until_idle()` waits for the agent and its inbox, not for running shell jobs.

`BackgroundCommands(max_commands=32)` bounds retained commands per mount.
Both the wait and command timeout are capped at 600 seconds. A network request
runs to completion and cannot set `wait_seconds`. At capacity, a new start evicts
the oldest completed command whose notification has been queued.

If none can be evicted, the start fails without launching anything. An evicted
ID is unavailable. Output capture is bounded independently for stdout and stderr
by the backend's `max_output_bytes`. The local background backend retains the
latest bytes of each stream, so progress and recent diagnostics remain visible
after the capture limit is reached.

Handles and captured output are live resources and are not restored from persisted
sessions or snapshots. Conversation snapshots exclude queued notifications and never
launches or reattaches to a process. IDs from another session or a previous mount
are rejected.

## Backend extension

`LocalShell` implements the optional `BackgroundShellBackend` protocol from
`harnessed.shell`. Additional backends implement `start(argv, *, cwd,
timeout_seconds) -> ShellProcess` as well as the existing `run` contract. The returned
handle supplies `snapshot()`, `wait()`, `write(text, *, eof=False)` and
`terminate()`. It owns bounded capture, its deadline and descendant cleanup;
cancelling `wait()` must not cancel the process. Terminal snapshots become visible
after cleanup has drained.

Run-only backends, including the current Docker/Bubblewrap worker transports,
support `Shell()`. With `Shell(background=BackgroundCommands())` they fail session startup with
`ConfigError`; there is no fallback to an unsandboxed local process.

Run `uv run python -m examples.applications.06_background_shell` for an offline example showing
registration, stdin, inspection, termination, retry and completion notifications.
