# Reuse a Docker sandbox across sessions

## Choose the lifetime

| What the application needs | Workspace plugin | What ends the container |
|---|---|---|
| An isolated workspace per session | `docker` | Unmounting the plugin |
| Several runs in one temporary workspace | The instance from `docker.temporary()` | Leaving the outer context |
| One workspace across requests or deployments | The instance from `docker.connect(ref)` | `await docker.remove(ref)` |

Use the outer context to prepare files before the first run and collect results
after the last one. Each run opens a separate conversation.

```python
from harnessed import Agent
from harnessed.integrations.docker import DockerSandbox
from harnessed.plugins import FileTools, ShellTools

docker = DockerSandbox(image="python:3.12-slim")

async with docker.temporary() as sandbox:
    await sandbox.filesystem.write("input.txt", "First draft")
    agent = Agent(model=model, plugins=[sandbox, FileTools(), ShellTools()])
    await agent.run("Edit input.txt and save it as report.txt.")
    await agent.run("Proofread report.txt in place.")
    await sandbox.export(source="report.txt", destination="./report.txt")
```

## Continue after a request

Create a container once. Save the opaque `ref.id` with the project or
conversation in your own storage. A session ID selects conversation history.
The application selects the workspace separately.

```python
from harnessed.integrations.docker import DockerSandboxRef

ref = await docker.create()
saved_id = ref.id


async def respond(saved_id: str, message: str) -> None:
    async with docker.connect(DockerSandboxRef(saved_id)) as sandbox:
        agent = Agent(model=model, plugins=[sandbox, FileTools(), ShellTools()])
        async with agent.session(id="c1", store=store) as session:
            await session.run(message)


await respond(saved_id, "Write your analysis to notes/findings.md.")
await respond(saved_id, "Continue from notes/findings.md.")
```

Each connection holds an exclusive worker in the container. A second connection,
concurrent session mount on the same instance, or removal while connected raises
`SandboxBusyError`. Sequential sessions share the files. A session's injected
services expire on unmount. The instance's `shell`, `filesystem`, `snapshot()`
and `export()` remain available until the connection closes. Rebuild an agent
bound to an instance inside each new connection.

The connected Linux worker serializes requests, locks the container's private
`/tmp` directory and uses child subreaping and procfs to clean up descendants
after each command. A command cannot rely on a detached background process
remaining available to the next call.

The image must include Python's `ctypes` and `fcntl` modules.
The runtime must support these Linux facilities.

Reconnect to the same Docker engine with matching image, runtime, Python,
environment, network and limits. A copied source is read only at creation.
Reconnect keeps files under `/tmp` and skips the workspace copy.
Each session checks declared executables on PATH and installs missing ones.

A connected instance is an explicit workspace. Use `Workspace.copy_from()` at creation or
write inputs through `sandbox.filesystem`. Session-time `Plugin.workspace()`
contributions require a session-owned workspace. Connected instances use
the configured network policy throughout and do not support per-command
network grants.

The application decides who may connect and when to remove idle containers. Call
`await docker.remove(ref)` when finished. Removing an already absent container
succeeds. A missing, stopped or restarted container cannot be resumed. Its tmpfs data only survives while the container keeps running.

## Save and restore a workspace

Keep writers idle while taking a snapshot. Persist the bytes before removing
the container. Restoring creates a fresh
container on the selected engine and uses the snapshot in place of any configured
copy source.

```python
from harnessed.integrations.sandbox import WorkspaceSnapshot

ref = DockerSandboxRef(saved_id)
async with docker.connect(ref) as sandbox:
    snapshot = await sandbox.snapshot()
await bucket.put("project.tar", snapshot.data)
await docker.remove(ref)

data = await bucket.get("project.tar")
restored = await docker.restore(WorkspaceSnapshot.from_bytes(data))
try:
    async with docker.connect(restored) as sandbox:
        report = await sandbox.filesystem.read("notes/findings.md")
finally:
    await docker.remove(restored)
```

For session-owned Docker and Bubblewrap workspaces use `await session.plugin(recipe).snapshot()`
before the session ends. The uncompressed archive contains directories and regular
files under `/workspace`, including files created after startup. Restoration
preserves read, write and execute permissions on files and directories. Treat snapshots
as sensitive data. Copy exclusions only apply when seeding from the host.

The archive must fit both `workspace_mb` and `max_transfer_bytes`, including
metadata, with at most 10,000 entries. Links, special files, ambiguous paths and
host-mounted workspaces are rejected. Restoration writes only inside the new
sandbox. Processes, `/tmp`, credentials supplied through the environment and
conversation history are outside the archive. Prepare tools installed under
`/tmp` again on the restored instance.
