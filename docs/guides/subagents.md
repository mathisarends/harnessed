# Work with subagents

Use `AgentTool` to offer a specialist as one tool. Use `Subagents` when the model
needs to manage background work or continue a child's conversation.

## Offer an agent as a tool

```python
from pydantic import BaseModel
from harnessed import Agent
from harnessed.plugins import AgentTool


class Review(BaseModel):
    approved: bool
    finding: str


reviewer = Agent(model="openai:gpt-4.1-mini", instructions="Review code for edge cases.")
researcher = Agent(model="openai:gpt-4.1-mini", instructions="Check API assumptions.")
coordinator = Agent(
    model="openai:gpt-4.1",
    plugins=[
        AgentTool(reviewer, name="review_code", description="Review a change.", output=Review),
        AgentTool(researcher, name="research"),
    ],
)
```

The coordinator's model decides when to call `review_code(task)` or `research(task)`.
Include all necessary context in the task. Each call opens a fresh child with
its own instructions, model, tools and policies. Neither side receives extra
coordination tools or instructions.

`research` returns the child's text. `review_code` uses the child's normal
[structured output](structured-output.md) validation and returns JSON such as
`{"approved":false,"finding":"Missing empty-list check."}`. The result includes
defaults and validator transformations. Failed runs, missing answers and JSON
exceeding the tool's character limit give tool errors. Run
`uv run python -m examples.applications.29_agent_tool` offline.

Pass a distinct `action=` enum member per tool to select it in
[`ApprovalRules`](approvals.md). Child approval requests go through the parent.
All agent tools share the [limits below](#limits-and-concurrency). While mounted,
`Subagents` sets those limits. Its management tools can only target its own
agents and conversations.

## Configure specialists

```python
from harnessed import Agent
from harnessed import ApprovalRules, Approvals
from harnessed.plugins import SubagentAction, Subagents

reviewer = Agent(
    model="openai:gpt-4.1-mini",
    instructions="Review the supplied code and explain concrete findings.",
)
coordinator = Agent(
    model="openai:gpt-4.1",
    plugins=[
        Subagents({"review": reviewer}, max_parallel=2, max_steps=8),
    ],
    approvals=Approvals(rules=ApprovalRules(allow=[SubagentAction.DELEGATE])),
)

# Inside an async function:
# async with coordinator.session() as session:
#     result = await session.run("Ask the reviewer to inspect this code: ...")
#     print(result.text)
#     for child in session.children:
#         print(child.id, child.agent, child.status, child.text)
#     print(session.usage, session.tree_usage)
```

Install the appropriate [provider extra](models.md) for provider-model strings.
The [offline example](examples.md#subagents) uses scripted models instead.

Children receive only the task unless `fork=True`. Configured backends determine
resource access. To share a service, list the same
[`Service`](../reference/sdk.md#share-services-between-sessions) in both agents. A
custom `ChildSessionFactory` opens the child through its own `child_session()`.

While mounted, `Subagents` lists available agents in the system prompt and
reserves seven tool names. Unknown agents and blank tasks fail before admission.

## Forks and follow-up runs

If the parent has already discussed the trade-offs of approach B, its model can
call `spawn("review", "Check approach B", fork=True)`. The supervisor captures
the retained conversation before the tool batch containing the call, even if the
child has to wait for a slot.

The child sees the current user request, previous completed tool batches,
retained summaries and their referenced resources. The fork uses
provider-neutral assistant messages and leaves model-private reasoning and
signed provider responses with the parent. The child uses its configured system
prompt, tools and approvals. Later parent messages reach it only when the parent
explicitly sends them.

`spawn`, `delegate`, `followup` and `wait` return a snapshot with `child_id`
for the conversation and `run_id` for the task. Audit events identify the
conversation with `child_session_id`.

After the answer arrives, the model can call
`followup(child_id, "Does your finding apply to Windows?")` and pass the new
`run_id` to `wait(child_id, run_id=run_id)`. Calling `wait(child_id)` always
retrieves the first run. Use `send` to steer a run that is still active.
`status`, `send` and `cancel` address the latest run. A follow-up consumes
another admission from `max_calls` and has its own step, token and time limits.
Grant `SubagentAction.FOLLOWUP` separately when configuring approvals.

Inspect `child.runs` for ordered run snapshots, or `child.latest` for the
most recent one. Each run has its own status, answer and usage. With a store,
reopening the original parent can continue a stored child. Without one,
the supervisor retains the child's terminal conversation for the life of
the mount. A copied parent can inspect receipts but cannot adopt another
parent's stored child.

## Background tasks and on-demand reports

Approve `Subagents.spawn`, `Subagents.send` and `Subagents.cancel` separately.
Explicit rules also apply to read-only `status` and `wait`.

| Tool | Behavior |
| --- | --- |
| `spawn(agent, task, *, fork=False, token_budget=None)` | Admit a task and return a JSON snapshot containing `child_id` |
| `status(child_id, timeout_seconds=10.0)` | Ask for a fresh report and wait at most `timeout_seconds` seconds for the answer |
| `send(child_id, message)` | Acknowledge guidance for the child's next step; queued children receive it when started |
| `wait(child_id, timeout_seconds=30.0, *, run_id=None)` | Return the child's current snapshot, waiting up to `timeout_seconds` seconds for completion |
| `followup(child_id, task, *, token_budget=None)` | Start another background run in a finished child conversation |
| `cancel(child_id)` | Cancel the child driver and drain its plugin cleanup before returning |
| `delegate(agent, task, *, fork=False, token_budget=None)` | Wait for a JSON receipt with IDs, status, text and usage |

Tool IDs are scoped to this parent session. Unknown IDs return tool errors.
`status` and `wait` accept timeouts from 0 through 3600 seconds. Expiry or
cancellation of a status/result waiter does not cancel a spawned task. A finished
child returns its existing state without invoking its model; a follow-up starts its next run. Repeated `spawn` calls with the same call identity return
the existing child rather than launching another one.

`status` does not load a transcript for a separate summarization request. The
child answers using its normal next-step context. The supervisor keeps a bounded
runtime projection (`activity`, completed steps, active tools and last tool
progress) and submits a correlated request through the child's inbox. The child
receives an `answer_status(request_id, message)` tool through a child-only
plugin. Its reply answers that request without finishing the task.

An in-flight model or tool call finishes before the next child step handles the
request; no second model driver is opened. Status answers consume normal child
steps and tokens and respect its limits. The model may fail to answer; a report
is a self-assessment, while runtime facts are recorded independently.

```json
{
  "child_id": "child-123",
  "run_id": "call-456",
  "status": "running",
  "activity": "tool",
  "steps_completed": 3,
  "active_tools": ["read_file"],
  "report": {"request_id": "report-456", "state": "pending", "text": ""}
}
```

One pending report is shared by concurrent or repeated queries. On timeout it
remains `pending`; its eventual answer is delivered to the coordinator's inbox as
a `subagent.status` notification. A successful reply has state `answered`. If the
child finishes before answering, its report becomes `unavailable`. Text deltas and
reasoning are not treated as progress reports.

Spawned task completion sends a `subagent.finished` notification. Inbox delivery
is visible at the next coordinator step and wakes an idle coordinator. Keep an
explicit `async with coordinator.session()` scope open for background work and
use `session.subscribe()` to observe subsequent turns.

`session.run()` and its stream describe one turn; `Agent.run()` closes its
session after that turn and therefore cannot keep background work alive after
returning. Completion notices are bounded previews; use `wait` to retrieve the
task result through normal tool result review and output limits.

See the offline [background example](examples.md#background-subagents).

## Limits and concurrency

| Option | Default | Meaning |
| --- | --- | --- |
| `max_parallel` | `3` | Simultaneous child lifetimes for this parent session |
| `max_calls` | `16` | Delegations admitted across the parent session, including previous mounts and stored history |
| `max_depth` | `1` | Maximum absolute depth, with the direct child at depth 1 |
| `timeout_seconds` | `180.0` | Seconds for a delegation, including its wait for a child slot, startup and execution; at most 3600 |
| `max_steps` | `8` | Maximum steps in each child turn |
| `token_budget` | `None` | Optional upper bound on the token budget of each child turn |

The coordinator can request a smaller budget for an individual run. For example,
with `Subagents({"research": researcher}, token_budget=20_000)`, the model can call
`spawn(agent="research", task="Investigate the competitors", token_budget=5_000)`.
That run gets 5,000 input plus output tokens. A request for 30,000 gets 20,000.
`delegate` and `followup` accept the same positive integer. Omitting it or passing
`null` uses the plugin setting, even after a run with a smaller budget.

The tool snapshot reports the delegation's local `token_budget`. In Python, inspect
`run.runtime.token_budget` and `run.requested_token_budget` to see how the
plugin setting affected the request. Replaying a call ID requires the same
requested budget.

Multiple calls in one model response can run concurrently, subject to
both the parent tool scheduler and `max_parallel`. `delegate` waits for completion;
`spawn` releases the coordinator after admission, including when its child is queued.
A delegated child failure returns a tool error and
does not cancel sibling delegations. Normal output limits and result review apply
to each delegation's tool result.

The delegation tool declares an explicit one-hour outer timeout so the ordinary
30-second tool timeout does not truncate specialist work. The configured timeout
usually expires first; cleanup is drained before the delegation returns.

The default `max_depth=1` permits direct children only. For nesting, raise the
absolute depth limit at each level. Children cannot raise an ancestor's limit.
Each parent has its own call and parallel limits.

Set [`Agent(limits=Limits(token_budget=100_000))`](sessions.md#set-limits-on-an-agent)
on the coordinator to share 100,000 tokens across the whole tree. If it has
spent 20,000, two children with 50,000 each share the remaining 80,000 with
the coordinator. Each child also obeys its own agent's ceilings. A smaller
child allowance caps its entire subtree. Unused tokens stay available to
siblings. A background child retains its original allowance while queued
and when its notification wakes the idle coordinator.

With `Limits` or `BudgetHints`, concurrent requests reserve estimated input and
capped output before calling the model. With no explicit generation cap, child
requests share the ancestor's available capacity according to `max_parallel`. A
waiting request rechecks the budget as reservations settle. Provider counts can
exceed the estimate.

By itself, a per-delegation token budget is checked between steps. When the
budget prevents another step, the child ends with status `limited` and
`stop_reason="token_budget"`. The receipt preserves any partial answer. With
`BudgetHints()` on the coordinator, the final 5% belongs to its summary.

`session.token_budget` tracks live usage for the current or latest turn.
`session.tree_usage` adds recorded child receipts to the current runtime's
local `session.usage`. Each receipt includes its descendants exactly once.
Receipts survive state export and restoration. Local model usage follows
the existing runtime lifetime. Running children and usage lost before a crash
receipt can be missing from this inspection total.

Tool resource scheduling remains session-local. Applications sharing writable
files or other mutable resources across children must coordinate those resources
in their shared backend or give children separate workspaces.

## Approvals and progress

The parent applies its normal policy to `delegate` and the other control tools. Trusting a start tool permits
delegation; the child's own tool policies still run. Every child approval request,
including explicit tool-local approvers, is routed through the parent responder.
During an owning parent turn, `session.stream()` delivers `ApprovalNeededEvent`, with the specialist
and child ID in the reason. Answer it through the parent session's
`session.approvals.allow(request_id)` or `session.approvals.deny(request_id)`.

`SubagentApprovalRequestedEvent` links the forwarded call ID to the original
child request ID. Both logs retain their own approval records. Remembered grants
remain at the parent, scoped to the child session, original tool and original
scope. They do not authorize siblings; revoking the parent grant takes effect on
the child's next request.

Child-local callbacks do not bypass this route. Without a configured parent
approver or an answering parent stream, approval is unavailable and the guarded
action does not execute. Spawned children can request approval after the
originating parent stream has ended; configure a session-wide parent approver
for that case. A finished stream is not an approval responder for later work.

Child `ToolProgressEvent` messages are forwarded as parent tool progress tagged
with the specialist and child ID. Child text and reasoning deltas stay in the
child session. Parent streams also expose recorded lifecycle and approval-link
events; their `RunResultEvent` still describes the parent turn.

## Ownership, persistence and recovery

The parent owns running children through the plugin's supervisor. Parent `abort()`,
session close, delegation timeout and plugin unmount cancel the child driver and
drain its plugin cleanup. Cancelling only a result waiter would leave the driver
running; the supervisor explicitly aborts it. Removing a runtime mount returns a
cancelled tool result so the parent's model history remains complete.

Parent `pause()` and `stop()` retain their normal step boundaries: the current
delegation finishes before either control acknowledges its boundary. `abort()`
interrupts it immediately, including background children while the parent is idle.
Spawned tasks are not awaited by a coordinator boundary; they remain owned until
completion or cancellation. Notifications follow the parent's normal inbox controls.
No child outlives the owning parent scope.

The parent records `SubagentStartedEvent` and `SubagentFinishedEvent`. The child
records `SubagentLinkedEvent` before starting work. `child_session.parent`
returns the link as a `ParentLink` with the parent's `session_id`, `turn_id` and
`call_id`. `session.children` returns immutable `ChildSession`
snapshots with IDs, originating turn/call IDs, status, answer, recorded usage and
`runtime` (`ChildRuntimeState`). `SubagentUpdatedEvent` records this bounded runtime
projection; `SubagentMessageSentEvent` records acknowledged guidance.
Reopening the parent session restores `session.children` from its checkpoint.

Child sessions write their commits through the parent session's store;
`commit.session_id` identifies the child. Without a parent store they remain
ephemeral. Reopen a child by its ID with
`specialist.session(id=child_session_id, store=sessions)`. Applications own execution
coordination, retention and deletion; deleting a parent does not cascade-delete
its children.

Child IDs derive from the parent session ID and delegation call ID. Identical
calls reuse recorded receipts. Changes to arguments, delegation mode or output
schema invalidate a replay. Reopening the parent marks unfinished children
`interrupted` without reopening them or repeating their tools.
Inspect the child's stored messages, checkpoint and external effects before
issuing a new delegation.

`SessionState` retains child references, bounded runtime state and terminal
receipts. Opening a copy marks unfinished children as interrupted, even if the
parent was idle when it exported the state. Copying never clones live work.

The parent commits its start record before opening the child and its receipt
before returning the tool result. Both update `children` in the parent's
checkpoint. Each session commits independently.

## Custom session factories

Like `Agent`, a `ChildSessionFactory` implements `child_session(request)`, an
async context manager yielding a `ChildRuntime` such as `Session`. Import these
protocols and `ChildSessionRequest` from `harnessed.children`. Honor the requested
ID, parent link, routed approver and optional reporter before starting work.
Own resources until the context exits.

Text tools use the original `submit` signature. For `AgentTool(output=T)`, the
runtime must accept `submit(..., output=T)` and return a handle delivering a
validated result with its `OutputValidatedEvent`.

A custom factory must seed a fork from `request.state`. For `request.resume`,
reopen the same child from that state or the parent store and validate its
original parent link before running work.

Forward the original `ChildSessionRequest` to `agent.child_session(request)`
to keep shared token accounting. A custom runtime that makes its own model
calls must coordinate reservations and usage with `request.parent_budget`.
