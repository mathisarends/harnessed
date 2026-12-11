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
| `Approvals(deny=[action])` | Denied | Run |
| `Approvals(default=Decision.ASK)` | Ask about every call | Ask |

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

## Respond to a request

Supply a sync or async callback as `approver=`. Return `request.allow()` for
one call, `request.allow(remember=True)` for a reusable grant, or `request.deny()`.
A reusable grant belongs to its action and approval scope. A tool without an
action key has a grant scoped to that registration. To revoke a grant use
`await session.approvals.revoke(request_id)`.

An active [UI stream](streaming.md) emits `ApprovalNeededEvent`. Use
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
        if isinstance(event, ApprovalNeededEvent):
            await session.approvals.allow(event.request_id)
```

While the context is open, approval questions that no open stream owns stay
pending until they are answered or their response timeout expires. Each is
announced as `ApprovalNeededEvent` on `session.subscribe(transient=True)` and
listed in `session.approvals.pending`, so a reconnecting client can find it. A
stream keeps answering its own turn. When that stream closes, its pending
questions are handed over to an open session responder instead of becoming
unavailable. Closing the last responder makes its held questions unavailable.
Precedence is unchanged: a parent session, then `reviewer=`, then `approver=`,
then live responders. Without a responder, headless runs never wait.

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

For example, an application can require a person to confirm every
medium-risk action that would otherwise be allowed.

```python
from harnessed import AutoReview, Decision
from harnessed.approvals import ApprovalReviewRequest, ReviewAssessment, RiskLevel


def release_policy(_request: ApprovalReviewRequest, assessment: ReviewAssessment) -> Decision:
    decision = assessment.default_decision()
    if decision is Decision.ALLOW and assessment.risk is RiskLevel.MEDIUM:
        return Decision.ASK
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
            return Decision.ASK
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
A final reviewer answer applies to one call. `ApprovalResolvedEvent` records its
source and optional rationale, and a denied tool result identifies the reviewer.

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
