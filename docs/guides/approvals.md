# Configure tool approvals

An agent allows every tool by default. Put the application policy on
`Agent(approvals=...)`. A tool publisher can give an action a stable identifier
that survives changes to the Python method, its parameters or its model-facing name.

```python
from enum import StrEnum

from harnessed import Agent, Approvals, Plugin, tool


class DocumentAction(StrEnum):
    PUBLISH = "publish"


class Documents(Plugin):
    @tool(action=DocumentAction.PUBLISH)
    def publish_revision(self, title: str) -> str:
        return f"Published {title}"


agent = Agent(
    model=model,
    plugins=[Documents()],
    approvals=Approvals(allow=[DocumentAction.PUBLISH]),
)
```

| Application policy | Matching calls | Other calls |
| --- | --- | --- |
| Omitted or `Approvals()` | All run | All run |
| `Approvals(allow=[action])` | Run | Denied |
| `Approvals(allow=[])` | Empty allowlist | Denied |
| `Approvals(ask=[action])` | Ask | Run |
| `Approvals(human=[action])` | Require fresh human confirmation | Run |
| `Approvals(deny=[action])` | Denied | Run |
| `Approvals(default=Decision.ASK)` | Ask about every call | Ask |
| `Approvals.auto(model=review_model)` | Apply explicit rules first | Request automatic review |

`default=` explicitly chooses the fallback. A custom `policy(call)` may decide
unmatched calls before that fallback. Explicit rules must agree whenever they
match the same call. A single action can cover several tools. Enum members of
different classes have separate identities even when their values coincide.
The SDK publishes `FilesystemAction`, `ShellAction` and `SubagentAction` in
`harnessed.plugins` for its built-in operations. Local one-off rules can reference a decorated method, for example
`ask=[Documents.publish_revision]`. String selectors are rejected. Tool hooks and
`session.tools.resolve()` accept the same
[selectors](tools.md#select-tools-without-repeating-names).
For external tools bind wire names once at the adapter using `actions=`.
The runtime checks the captured registration when it executes the scheduled call.
`readonly=True` describes tool behavior and does not decide permission.

## Combine automatic review and human confirmation

Use `Approvals.auto(model=review_model)` to send unmatched calls through the
approval flow. A separate model assesses risk and user authorization. The
built-in policy can allow, deny or ask a person. Without a responder, a
handoff leaves the action blocked.

```python
from harnessed import Agent, Approvals

agent = Agent(
    model=worker_model,
    plugins=plugins,
    approvals=Approvals.auto(model=review_model),
)
```

This is shorthand for `Approvals(default=Decision.ASK, reviewer=AutoReview(model=review_model))`.
You can add exceptions without changing that fallback. Here reads run
directly, deletes always require a person, and other calls go through
review unless an existing grant matches.

```python
from harnessed import Approvals
from harnessed.approvals import RiskLevel
from harnessed.plugins import FilesystemAction

approvals = Approvals.auto(
    model=review_model,
    allow=[FilesystemAction.READ],
    human=[FilesystemAction.DELETE],
    max_risk=RiskLevel.LOW,
    approver=confirm_with_user,
)
```

The shortcut also accepts `deny=`, `guard=` and `timeout_seconds=`.
For a different fallback or a custom reviewer, use the full constructor.
Setting `reviewer=` alone leaves the default allow policy in place.
The following policy denies unmatched actions and reviews only selected tools.

```python
from harnessed import Approvals, AutoReview, Decision
from harnessed.approvals import RiskLevel
from harnessed.plugins import FilesystemAction, ShellAction
from harnessed.tools import PreparedToolCall


def restrict(plan: PreparedToolCall) -> Decision:
    if plan.call.arguments.get("path") == "release.json":
        return Decision.HUMAN
    return Decision.ALLOW


approvals = Approvals(
    default=Decision.DENY,
    allow=[FilesystemAction.READ],
    ask=[FilesystemAction.WRITE, ShellAction.EXECUTE],
    human=[FilesystemAction.DELETE],
    guard=restrict,
    reviewer=AutoReview(model=review_model, max_risk=RiskLevel.LOW),
)
```

The optional synchronous `guard(plan)` runs after rules and fallback policy on
every call still eligible to run. It sees the captured registration, arguments
and execution target. The most restrictive requirement wins across the policy,
guard and final `ToolPolicy` hook result, in descending order of precedence
`DENY`, `HUMAN`, `ASK`, `ALLOW`. A guard can require confirmation for an
allowlisted call. It cannot undo a denial. The example compares a literal
argument. Enforce filesystem boundaries in the backend.

`Decision.HUMAN` skips remembered grants, the reviewer and generic
`RequestApproval` hooks. The application approver or live UI must collect a
fresh decision. A configured approver is a trusted bridge to a human. Make
sure it actually prompts a person when `request.human` is true. The SDK
cannot authenticate who is behind a callback. UI clients should hide the
remember option when `Approval.NeededEvent.human` is true. Only a one-off user
answer is accepted. With no responder, the action is unavailable.

Use `await context.approve(reason, human=True)` inside a tool, or
`await session.approvals.request(call, reason, human=True)` for a direct
question. Forwarding to a parent preserves this requirement.

## Respond to a request

When upgrading from 0.36.0, expect a new prompt for actions covered by an
old grant. Reopening preserves the record for inspection. Only a fresh
approval can establish a grant with the new argument and target checks.

Supply a sync or async callback as `approver=`. Return `request.allow()` for
one call, `request.allow(remember=True)` for a reusable grant, or `request.deny()`.
A reusable grant matches the action, scope, execution target and exact JSON
arguments. Object key order and call IDs do not affect matching. For example,
remembering `git status` leaves `git fetch` subject to review. Tools without an
action key use their registration. When a workspace backend cannot report its
target, replacing the tool registration also requires a fresh grant.

To deliberately group equivalent arguments, supply a synchronous
`grant_key(call)` returning a nonempty string for the group or `None` to keep
exact matching. This replaces only the argument comparison. Include every
argument that affects the operation's authority in the group. For example, a
read tool can group page numbers by validated document ID. Use distinct
`scope=` values for different questions within one tool. To revoke a grant use
`await session.approvals.revoke(request_id)`. Use `session.approvals.grants`
to inspect all grants. `grant_for(name, scope=...)` returns the latest matching
record by name and scope only and cannot predict authorization for new arguments.

An active [UI stream](streaming.md) emits `Approval.NeededEvent`. Use
`await session.approvals.allow(request_id)` or `await session.approvals.deny(request_id)`.
A repeated identical response is idempotent. A contradictory response fails.
A question without a responder yields an unavailable result.
`run()`, `submit()` and raw subscriptions install no UI responder. Answering
such a question raises `ApprovalUnavailable` saying that no live responder held it.

Some turns have no stream that could answer them: a turn started by
`session.steer()` while idle, or by a background subagent's notification. Keep a
session-scoped responder open for them:

```python
async with session.approvals.responder():
    async for event in session.subscribe(transient=True):
        if isinstance(event, Approval.NeededEvent):
            await session.approvals.allow(event.request_id)
```

While the context is open, approval questions that no open stream owns stay
pending until they are answered or their response timeout expires. Each is
announced as `Approval.NeededEvent` on `session.subscribe(transient=True)` and
listed in `session.approvals.pending`, so a reconnecting client can find it. A
stream keeps answering its own turn. When that stream closes, its pending
questions are handed over to an open session responder instead of becoming
unavailable. Closing the last responder makes its held questions unavailable.
For ordinary questions a parent session takes priority, followed by `reviewer=`,
`approver=`, approval hooks and live responders. Each question captures its
configured responders together. Mounting a replacement `Approvals` applies to
new questions. Independently installed reviewer and approver services remain
fallbacks for omitted settings. Without a responder, headless runs never wait.

In 0.36.0, passing `reviewer=` or `approver=` also registered that object as
a service. In 0.37.0 these options belong to the `Approvals` policy. If a
plugin depends on a responder through `needs(...)`, register that service
explicitly. To ask for an approval from a tool, use `context.approve(...)`.

## Review an approval with a model

Use `reviewer=AutoReview(...)` to give a model the first chance to answer an
approval request. The same policy still controls which calls require approval.

```python
from harnessed import Approvals, AutoReview
from harnessed.plugins import ShellAction

approvals = Approvals(
    ask=[ShellAction.EXECUTE],
    reviewer=AutoReview(model=review_model),
)
```

The model assesses the action's intrinsic risk and how closely the user
authorized its target and side effects. Python makes the decision from the
validated assessment. The built-in policy uses the following rules.

| Assessed risk | Unknown authorization | Implied by the task | Explicitly authorized | Prohibited by user |
| --- | --- | --- | --- | --- |
| Low | Ask | Allow | Allow | Deny |
| Medium | Ask | Ask | Allow | Deny |
| High | Ask | Ask | Ask | Deny |
| Critical | Deny | Deny | Deny | Deny |

Set `max_risk=RiskLevel.LOW` to require human confirmation for assessments
above low risk. A denial stays final. This ceiling also applies to a custom
Python review policy. Written policies supplied via `instructions=` produce
no risk score and cannot be combined with a ceiling. The ceiling applies to
calls that reach review. Use `human=` when even a matching grant must be ignored.

For example, an application can require a person to confirm every
medium-risk action that would otherwise be allowed.

```python
from harnessed import AutoReview, Decision
from harnessed.approvals import ApprovalReviewRequest, ReviewAssessment, RiskLevel


def release_policy(_request: ApprovalReviewRequest, assessment: ReviewAssessment) -> Decision:
    decision = assessment.default_decision()
    if decision is Decision.ALLOW and assessment.risk is RiskLevel.MEDIUM:
        return Decision.HUMAN
    return decision


reviewer = AutoReview(model=review_model, policy=release_policy)
```

The policy can be synchronous or asynchronous. It receives the original approval request and one
assessment with `risk`, `authorization` and `reason`. It can use
`request.approval.request_id` to correlate that assessment with the final
resolution, including when a person answers. To give the model the decision
itself, use `AutoReview(model=review_model, instructions=review_policy)` with a
written policy. Choose one decision policy per reviewer.

`AutoReview` runs each request in a separate agent session with a structured
output and no application tools. It sends the pending call and its exact
arguments alongside a bounded text transcript of the retained conversation.
The transcript prioritizes user inputs and gives recent tool calls and results a
separate budget. It excludes system messages, private reasoning, images, and
synthetic observations. By default risk assessments receive role-labelled JSON
entries and a count of omitted entries. Written policies receive the plain-text
transcript.

### User instructions and steering

Text passed to `session.run()`, `submit()`, `stream()` or `steer()` at the
application boundary counts as user input. An adapter that multiplexes people
and software can declare the source explicitly.

```python
from harnessed.models import InputOrigin, UserMessage

await session.steer(UserMessage(chat_text, origin=InputOrigin.USER))
await session.steer(UserMessage(notification, origin=InputOrigin.APPLICATION))
```

A bare `UserMessage` defaults to application data. SDK child notifications carry
subagent origin. Plugin-submitted strings and background notifications are
application data. Use `request.user_instructions` for the original human text
in admission order, including pending steering for this turn. File attachments,
tool output and application messages do not enter this collection. The session
persists this text across compaction and checkpoint restore. Older checkpoints
have no verified instructions from before the upgrade.

If the instructions change while a reviewer is approving a call or while the
call waits to execute, the SDK blocks the stale approval. A new call gets a
fresh review. A follow-up queued for a separate turn takes effect when that
turn starts. The default risk policy hands off when there is no verified user
text to support an allow. Automatic review also hands off when the original
instructions exceed 32,000 characters, unless an application context callback
takes responsibility for selecting evidence.

### Execution context

Both the Python policy and the model receive the execution target captured
from the tool registration. Import the execution types from `harnessed.models`.

```python
from harnessed.models import ShellExecution


def release_policy(request: ApprovalReviewRequest, assessment: ReviewAssessment) -> Decision:
    decision = assessment.default_decision()
    target = request.execution
    if decision is Decision.ALLOW and isinstance(target, ShellExecution):
        if target.cwd != release_directory:
            return Decision.HUMAN
    return decision
```

`ShellExecution` describes the effective working directory. `FilesystemExecution`
describes the workspace used for relative paths. The built-in sandbox backends
also provide their workspace root, network mode and read-only workspace setting.
`ExternalExecution` identifies the configured MCP server and remote tool.
Direct questions and tools without target metadata have `execution=None`.

To extend, redact, or replace conversation evidence, pass
`context(request, transcript) -> str` to `AutoReview`. The callback receives the
text transcript, supplemented with admitted instructions when the transcript
does not contain them in full. Its result replaces both the transcript and
the separately supplied original instructions in the model request. The
pending call and its execution target remain separate fields.

For a custom reviewer, implement
`async review(request: ApprovalReviewRequest) -> ApprovalResponse | None`.
Import the request and the optional `ApprovalReviewer` protocol from
`harnessed.approvals` and `ApprovalResponse` from `harnessed.models`.
A final reviewer answer applies to one call. `Approval.ResolvedEvent` records its
source and optional rationale, and a denied tool result identifies the reviewer.
The optional `review` on a resolution retains the recommendation, reason,
risk and authorization separately from the final answer. On handoff it is
also available to the approver as `request.review` and the UI as
`Approval.NeededEvent.review`. Written policies omit risk and authorization.

When a policy returns `Decision.ASK`, the model answers `ask` under a written
policy, or a custom reviewer returns `None`, the configured
`approver=` takes over. Without one, the existing approval hooks and active UI
stream can answer. A reviewer denial ends the request. A failed or timed-out
review or a handoff without a responder leaves the call blocked. The reviewer
and any subsequent responder share the same approval timeout.
For actions that need review each time, UI responders should approve individual
requests. An existing remembered grant may satisfy an approval before review.
Forwarded child requests use the parent's approval route and conversation.

The [command reviewer example](examples.md#reviewing-approvals) shows this flow
with a simulated shell backend. Backend permissions and sandbox restrictions
still apply to approved calls.

## Response timeouts

`Approvals(timeout_seconds=120)` sets the default approval response timeout for the whole
session, in seconds. It applies to tool-policy questions, questions inside a tool, direct SDK requests and forwarded subagent questions.
Callbacks, services, hooks and stream responders use the same timeout. The
default is 300 seconds; values must be finite and positive.

There are two configuration levels:

```python
# Application default for every approval question.
Approvals(approver=approve, timeout_seconds=120)

# Inside a running tool: inherit the application default.
await context.approve("Deploy to production?")

# Give this one question a different response timeout.
await context.approve("Deploy to production?", timeout_seconds=30)
```

`context` is the framework-supplied `Inject[ToolContext]` parameter of a tool method;
`approve()` is a helper on that context, not a separate model-facing tool or hook.
See the [complete tool example](tools.md#ask-for-approval-inside-a-tool).

The lower-level equivalent is
`await session.approvals.request(call, reason, timeout_seconds=30)`, where `call` is a
`ToolCall`. Omitting `timeout_seconds`, or passing `None`, inherits the configured default.
An explicit value replaces it for this question and may be shorter or longer.
For example, `timeout_seconds=300` allows five minutes even when the default is 120
seconds. The application default is not a maximum. Overrides do not change later
questions. Invalid overrides are rejected before recording a question, even when
a reusable grant exists.

The response timeout starts when the session waits for the answer. Each question captures its timeout before recording the request. An existing grant answers immediately without waiting.
Expiration raises `ApprovalUnavailable` and records an unavailable resolution;
it is distinct from an explicit `DENY`. Late answers cannot authorize the action.
Tool-policy and in-tool approval failures produce an unavailable tool result.

Time spent waiting for approval does not consume the asking task's tool execution
timeout. Execution resumes with its remaining budget after the answer, including
when a tool asks more than once. Concurrent tasks keep their own budgets; an
approval requested by a background task does not suspend work in its parent task.
Explicit run cancellation and outer application or subagent deadlines still
interrupt the wait. Forwarding a child's approval does not extend the child's
existing response deadline; the parent's response timeout can end it earlier.

Configure approval response timeouts on `Approvals`, and tool execution timeouts
on `ReActLoop(tool_timeout_seconds=...)` or `@tool(timeout_seconds=...)`.
The [API decision and rationale](../contributing/approval-timeouts.md) explain
these responsibilities.
