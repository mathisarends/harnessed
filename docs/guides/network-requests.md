# Network access for one command

`ShellTools(network_on_request=True)` keeps a [sandbox](sandboxes.md) offline and lets the
model ask for the network for a single command, for example to install a package:

```python
from harnessed import Agent, Approvals
from harnessed.integrations.docker import DockerSandbox
from harnessed.integrations.sandbox import Workspace
from harnessed.models import ApprovalResponse
from harnessed.plugins import ShellTools


def confirm(request) -> ApprovalResponse:
    arguments = request.call.arguments
    print(arguments["argv"], arguments["reason"])
    return request.allow() if input("Allow? [y/N] ") == "y" else request.deny()


agent = Agent(
    model=model,
    plugins=[
        DockerSandbox(image="python:3.12-slim", workspace=Workspace.copy_from("./project")),
        ShellTools(network_on_request=True),
    ],
    approvals=Approvals(approver=confirm),
)
```

The option adds the arguments `network` and `reason` to the `run_command` tool. A call with
`network=True` asks the [reviewer, approver or live UI](approvals.md#respond-to-a-request),
even under a policy that allows everything. Without one, or without a reason, the
command does not run.

The request's `execution.network` is `"enabled"`, so a remembered grant for an offline
command does not cover it. Approval rules for `ShellAction.EXECUTE` apply to both kinds
of calls; use [`guard=`](approvals.md#combine-automatic-review-and-human-confirmation) to
decide by `plan.execution.network`.

## In the sandbox

Docker connects the running container for the command and disconnects it afterwards.
Workspace, installed tools and resource limits stay the same. Other calls wait
meanwhile. A process that an earlier command left running would get access too, so the
command is refused until that process has stopped. If the container cannot be
disconnected, the sandbox closes.

Approval covers a command, not what it reads. Install scripts and configuration files in
the workspace may come from earlier commands and run with network access as well.

## Supported workspaces

Bubblewrap and `LocalWorkspace` do not support requests, and the session fails to start
with `ConfigError`. No backend detects reliably that a command failed because it was
offline; the tool instructions tell the model that commands have no
network.

A [custom sandbox](sandboxes.md#implement-another-backend) supports requests when its
shell implements `run_with_network()` of `SupportsNetworkCommands` from `harnessed.shell`.
It raises `NetworkUnavailable` from `harnessed.errors` when it did not start the command.
