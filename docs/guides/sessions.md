# Conversations, persistence and explicit state

`Agent` holds reusable configuration. `Agent.session()` opens a live conversation;
`SessionState` is an immutable value that your application can save and inject
into another session. Harnessed does not store anything itself. Sessions are in
memory, and the application decides where their state goes by passing a
`SessionStore`: two methods, `read` and `write`, against its own database or
files. Harnessed decides when to write, what to write and how to reopen.

A persisted session has two parts. Its **messages** are written once each and
never change. Its **checkpoint** (`SessionCheckpoint`) is one small document that
every write replaces: which messages the model still sees, queued input, approval
grants, plugin values, subagents and how far the open turn got. Harnessed stores
state, not events, so reopening does not replay a history.

## Persist sessions with a store

```python
from harnessed import Agent
from harnessed.sessions import SessionCommit, SessionStore, StoredSession


class PostgresSessions(SessionStore):
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def read(self, session_id: str) -> StoredSession | None:
        async with self._pool.acquire() as db:
            checkpoint = await db.fetchval("SELECT body FROM sessions WHERE id = $1", session_id)
            if checkpoint is None:
                return None
            rows = await db.fetch(
                "SELECT body FROM messages WHERE session = $1 ORDER BY position", session_id
            )
            return StoredSession([row["body"] for row in rows], checkpoint)

    async def write(self, commit: SessionCommit) -> None:
        async with self._pool.acquire() as db, db.transaction():
            await db.executemany(
                "INSERT INTO messages (session, position, body) VALUES ($1, $2, $3)",
                [(commit.session_id, m.position, m.to_json()) for m in commit.messages],
            )
            await db.execute(
                "INSERT INTO sessions (id, body) VALUES ($1, $2) "
                "ON CONFLICT (id) DO UPDATE SET body = excluded.body",
                commit.session_id,
                commit.checkpoint.to_json(),
            )


sessions = PostgresSessions(pool)
agent = Agent(model=model, instructions="Include source URLs.")

async with agent.session(id="voyager", store=sessions) as session:
    await session.run("Compare the Voyager missions.", max_steps=20)

# A later request or process continues the same conversation.
async with agent.session(id="voyager", store=sessions) as session:
    await session.resume()  # Finishes a turn that a crash interrupted, if any.
    await session.run("Explain their different trajectories.")
```

A session opened with `id=` and `store=` reads that ID once. When the store holds
it, the session continues there, including a paused or interrupted turn;
otherwise it starts fresh under that ID. Without `id=` the session gets a fresh
ID and nothing is read. Key your rows by `commit.session_id`. Harnessed never
opens, closes or retries an application-owned repository, pool or transaction.

`read` returns a `StoredSession(messages, checkpoint)` of documents: each is a
JSON-compatible dict, a JSON string or JSON bytes, exactly as `to_dict()` or
`to_json()` produced it. Return every message of the session.

`write` receives each `SessionCommit`. Insert its messages keyed by session and
position, and replace the checkpoint, in one transaction. The
[SQLite store](https://github.com/mathisarends/harnessed/blob/main/examples/applications/_sqlite_sessions.py)
is a complete implementation to copy. Run
`uv run python -m examples.applications.16_session_commits` to see it reopen a
conversation.

Without a store, nothing is written and `flush()` does nothing. `state=` then
continues a `SessionState` in memory. With a store, sessions reopen by ID:
`state=` is accepted for an ID the store does not hold, for example to import a
conversation, and is otherwise rejected with `ConfigError`.

### What a commit contains

| Member | Meaning |
| --- | --- |
| `session_id` | The session the commit belongs to |
| `messages` | `StoredMessage` values recorded since the previous commit, possibly none |
| `checkpoint` | The current `SessionCheckpoint`, which replaces the stored one |
| `events` | The recorded events since the previous commit, for the application's own use |

A `StoredMessage` holds the typed `message`, its `position` in the conversation
and the `turn_id` it belongs to. `summary` marks a summary that compaction
wrote; the latest one leads the conversation after reopening. `instructions` names
the source whose instructions a message states or withdraws. Positions start at
zero and advance once per stored message, including summaries.

The system prompt and events take no positions. `checkpoint.next_position`
counts the messages written so far. Compaction keeps their positions stable.
Importing state into a new session numbers the retained messages from zero. Each
image or spilled tool output travels with the first message that uses it and is
stored once.

A write contains the new messages and the checkpoint, not the conversation before
them. The checkpoint grows by the position of each turn and step until compaction
drops them. It holds image bytes only while queued input or an unreviewed tool
result is the only place that uses them.

Harnessed never reads `events` back. Use them to
[update your own rows](#commit-application-changes-atomically) in the same
transaction. Custom recorded events are handed over there too; the session does
not store them.

### When commits arrive

Commits are written inline at durability barriers, and the session waits for
`write` before it continues: input admission/removal, model request intent, tool
execution intent and receipts, reviewed tool results, turn completion, controls,
approval changes, feature-owned instruction state, compaction and custom recorded
events. Thus an awaited `run()` has written its final reply, and `pause()` waits
for the completed step's commit. Model and tool execution happens between commits,
so keep database transactions inside `write` and outside model calls.

`write` runs inside log admission: the session holds its admission lock until it
returns. It may read the session, for example `session.state()` or `messages`, but it must not write to or flush its own session. A call such as
`flush()`, `emit()`, `append_message()` or `steer()` from `write` raises
`SessionStateError`, which fails the commit like any other store error. Harnessed
cannot detect tasks that `write` spawns: such a task waits until `write` returns,
so awaiting it from `write` deadlocks the session.

By default a write may take as long as it needs, and cancelling a waiter does
not interrupt it: abort and close wait for the write in progress. If the caller
cancels `submit()` during its input commit and the commit succeeds, the session
runs the accepted input even though the caller receives no handle.

Pass `commit_timeout_seconds=` to `agent.session()` to bound each write. When
the deadline expires, `write` is cancelled and the commit fails with
`CommitTimeout` from `harnessed.errors`, following the failed-commit path below.
Subagent sessions share their parent's deadline.

Other recorded events, such as `ToolProgressEvent`, are collected and travel with
the next barrier, `await session.flush()` or close. Text/reasoning deltas and
tool-argument previews are `TransientEvent` values: they never enter a commit.
The assembled assistant message, including a captured
interrupted partial reply, enters the log as one event. Custom `RecordedEvent`
values are barriers and await a commit for each emitted event; declare a custom
`TransientEvent` for frequent UI-only progress.

Subagent sessions write through their parent's store, each under its own
`commit.session_id`. A child's `commit.checkpoint.parent.session_id` links
it to its parent, for example to fill a `parent_id` column.

### When a commit fails

An exception raised by `write`, or `CommitTimeout` after an expired
`commit_timeout_seconds`, reaches the waiting `run()`, `RunHandle.result()` or
stream iterator. The session then rejects further admissions with the same
error, cancels active work for cleanup and does not retry. Controls such as
`abort()` that need a commit raise the same error, while closing the session
still completes.

A failed input commit therefore prevents the input from running, and a failed
model or tool intent commit prevents its execution. Applications map these
exceptions to their HTTP, SSE, WebSocket or job-status API. Resolve the storage
failure and reopen the session by its ID; the uncommitted turn is lost rather
than half-applied.

A lost acknowledgement can leave the client uncertain even when the database
committed. Reopen and reconcile using application IDs rather than blindly
rerunning external actions. Harnessed does not coordinate concurrent writers:
serialize execution for each conversation through your job runner or ownership
mechanism, and use the repository's own revision or lock if two workers can race.

### Commit application changes atomically

`commit.events` holds the typed recorded events since the previous commit, in
order, so `write` can map domain rows from the same commit:

```python
for event in commit.events:
    match event:
        case InboxAddedEvent(message=message):
            rows.append((message.id, "customer", message.text))
        case AssistantMessageEvent(message=message):
            rows.append((message.id, "agent", message.text))
```

Write the mapped rows with the messages and the checkpoint in one
application-owned transaction, and return only after it committed. If the
transaction raises, all writes roll back and the session stops as described
above. Separate writes before `session.run()` are not automatically enrolled.
Events include those that compaction removes from the working context. Opening a
stored session does not hand over old events again, and importing a
`SessionState` creates none.

The executable [atomic store
example](https://github.com/mathisarends/harnessed/blob/main/examples/applications/_atomic_commits.py)
maps `InboxAddedEvent` to an accepted user message and `AssistantMessageEvent`
to an assistant message. `UserMessageEvent` also records an admitted input
during execution, so treating both input events as separate domain messages
would create duplicates. Applications choose their own projections, metadata and
final/draft-message semantics; an assistant event can be an intermediate tool
reply.

Stable message IDs support application upserts. The
[repository](https://github.com/mathisarends/harnessed/blob/main/examples/applications/_atomic_repository.py)
uses a real SQLite transaction for this offline example, with no SDK imports.
Run `uv run python -m examples.applications.18_atomic_commits`. No database
driver, Unit-of-Work abstraction or web-framework integration is added to
Harnessed.

### Stored documents

Messages and checkpoints are frozen, Pydantic-validated dataclasses. A store only
needs their encodings:

```python
document = commit.checkpoint.to_dict()  # JSON-compatible dict for a JSONB column.
text = message.to_json()  # Or a canonical JSON string for a text column.
```

`StoredMessage`, `SessionCheckpoint` and `SessionState` each have `to_dict()`,
`from_dict()`, `to_json()` and `from_json()`. They perform no I/O and need no
plugin catalog. Serialization is synchronous; offload messages with large images
in async stores. The
[typed document example](https://github.com/mathisarends/harnessed/blob/main/examples/applications/17_typed_documents.py)
keeps JSONB-style documents in a
[repository](https://github.com/mathisarends/harnessed/blob/main/examples/applications/_conversation_repository.py)
free of SDK imports.

The documents carry no version number, and your application needs no migration
step when Harnessed adds to them:

| Stored document | On reading |
| --- | --- |
| Has fields this version does not know | They are ignored. |
| Lacks fields this version added | They get their default. |
| Message with `role` instead of `type` | It opens. The next export writes `type`. |
| Checkpoint with an unreadable part | That part is dropped with a logged warning. An open turn is closed and its unanswered tool calls report an unknown outcome. |
| Message that is invalid or missing from the visible conversation | Opening fails with `SessionFormatError`. |
| Two messages at the same position, even identical ones | Opening fails with `SessionFormatError`. |
| Documents of another session | Opening fails with `SessionFormatError`. |

The conversation therefore opens even when its checkpoint cannot be read. Only
the started turn and the settings in the unreadable part are lost. A checkpoint
holds records of its own rather than session events, so a change to an event
class does not change the documents a store holds.

A remembered grant keeps the tool or identity and the scope it allows, not the
arguments of the call it answered. Revoked and one-off decisions are not stored.
Unreadable approval data is dropped, which removes grants and never adds one.
Without any readable checkpoint, the model sees the latest summary and every
stored message.

The message rows are a complete archive of the conversation, including messages
that compaction replaced for the model. `message.message` is the SDK's typed
message union. Narrow with `isinstance(value, UserMessage)` from
`harnessed.models`. Keep large attachments in application storage when the
document size matters.

## Persist a deliberate pause

```python
from harnessed.models import UserMessage

async with agent.session(id="investigation", store=sessions) as session:
    handle = await session.submit("Investigate the outage.", max_steps=20)
    await session.pause()
    await session.append_message(UserMessage("Checks passed."))

# The previous Python handles close; the stored turn remains paused.
async with agent.session(id="investigation", store=sessions) as session:
    await session.resume()
    await session.wait_until_idle()
    print(session.messages[-1].text)
```

Closing a paused session that has a store writes its open turn,
completed steps, limits, active time, queued inputs and active approval grants. Reopening keeps
it paused until `resume()`; committed tools are not replayed. Live result handles,
Python stacks, plugin counters, processes and connections do not survive closure.
Closing an unpaused session still aborts and cleans up its unfinished work.

## Resume after a crash

A crash is a pause nobody asked for. A session whose process died mid-turn, or
with input still queued, reopens as paused. Opening it calls no model and runs
no tool:

```python
async with agent.session(id="investigation", store=sessions) as session:
    await session.resume()  # Does nothing when no work was interrupted.
    await session.run("What did you find?")
```

`resume()` continues the turn where the last commit left it. To drop the
interrupted turn instead, call `abort()`.

| Interrupted work | On `resume()` |
| --- | --- |
| Model call | Repeated. It does not use up another step of `max_steps`. |
| Tool call with a recorded result | Reused. A result that was not reviewed yet passes through `ReviewToolResult`. |
| Tool call that never started | Runs now. |
| Tool call waiting for approval | Asks again. |
| Started tool call, `@tool(readonly=True)` or `@tool(idempotent=True)` | Runs again, through the usual approval checks. |
| Started tool call, any other tool | Does not run again. Its result has `ToolStatus.UNKNOWN` and tells the model that the outcome is unknown. |
| Tool call whose cancellation or result was recorded | Keeps that result. |
| Running subagent | Marked `interrupted`. The model can start a follow-up run. |

Harnessed cannot know whether an action took effect when the process died before
its result was stored. `ToolStatus.UNKNOWN` marks exactly these calls, in the
tool message and in `turn.completed_tools`, so an application can reconcile
external state without reading the text.

A turn that is aborted instead of resumed and a turn whose checkpoint was lost
report them the same way. For actions that must not happen twice, let the
external system detect duplicates, for example through an idempotency key
derived from the tool's arguments; that is also what makes a tool safe to
declare `idempotent`.

Each commit also stores the active time the open turn has spent. Time between
the last commit and the crash is not counted, so a resumed turn can run slightly
longer than its `timeout_seconds`. A turn whose stored time already reaches the
timeout ends with `TurnOutcome.TIMEOUT` on `resume()`, before another model call
or tool.

`run()` raises `SessionStateError` on a paused session, because its result could
not arrive before `resume()`. `submit()` still queues input there.

Queued or open structured work needs its output type again:
`agent.session(id=..., store=..., restore_outputs=[YourOutputType])`. The stored
work names the type by module and qualified name, and stored JSON never imports
Python code. The type as it is now decides validation, so a field added since the
work was stored is asked for and checked.

To create an independent branch, open `session.state()` under a new ID.

## Continue from application-owned state

```python
from harnessed import Agent
from harnessed.sessions import SessionState

agent = Agent(model=model, plugins=plugins)

# repository and conversation_id belong to your application.
payload = await repository.load(conversation_id)
state = SessionState.from_json(payload) if payload is not None else None

result = await agent.run("Continue investigating the issue.", state=state)
await repository.save(conversation_id, result.state.to_json())
print(result.text)
```

Omit `state` to start empty. Supply a `SessionState` to continue its conversation.
Each open session without `id=` has a fresh runtime ID for correlation. Your application owns
conversation keys, authorization, revisions, deletion and expiration. Coordinate
concurrent writes through your repository, for example with revision checks.

For several turns in one live session:

```python
async with agent.session(state=state) as session:
    await session.run("Inspect the project.")
    result = await session.run("Explain your findings.")
    next_state = session.state()

await repository.save(conversation_id, next_state.to_json())
```

`result.state` belongs to that result's terminal turn boundary. Awaiting an old
handle after a later turn finishes still returns the old turn's snapshot.
`session.state()` captures the conversation at any time while the session is
open. During a turn it ends before the first tool call that still lacks a result,
so the value is always complete enough to continue from. Capturing it does not
call a model, trigger compaction or write to a storage backend.

A state never contains the open turn's remaining work, queued input or pending
approvals; reopen from a store to continue those. A discarded queued run has no
executed turn; its result carries the conversation state at that moment.

## Start from a message history

A conversation that began elsewhere, or a history the application writes by
hand, starts a session through `SessionState.from_messages()`:

```python
from harnessed.models import AssistantMessage, ToolCall, ToolMessage, UserMessage
from harnessed.sessions import SessionState

lookup = ToolCall("lookup", {"order": "A-17"})
state = SessionState.from_messages(
    [
        UserMessage("Where is order A-17?"),
        AssistantMessage("", tool_calls=(lookup,)),
        ToolMessage("Shipped on Monday.", tool_call_id=lookup.id),
        AssistantMessage("It shipped on Monday."),
    ]
)

result = await agent.run("When will it arrive?", state=state)
```

The messages, oldest first, become the retained history; the state is an
ordinary `SessionState`, so `agent.session(state=state)` and a store import for
an ID the store does not hold accept it as well. Importing never executes a
tool, so every tool call needs its `ToolMessage` before the next assistant
message.

System instructions belong to the `Agent`, and a `SystemMessage` is rejected. An
image given as an `ImageReference` needs its bytes as an `AssetValue` in
`assets=`, and `assets=` holds only the referenced images; an `ImagePart` URL
needs none. An invalid history raises `SessionFormatError` naming the violated
rule.

Imported messages belong to no recorded turn or step. They can be compacted
before the first model call when they exceed the input budget, while
`keep_last_steps` protects recorded steps. The import keeps no plugin session values,
spill text, child sessions or compaction metadata; capture a `SessionState` to
carry those. `SessionState.from_messages(session.messages)` therefore copies
only the messages of a live session.

## Snapshot contents and compaction

Snapshots contain the active summary, retained messages and the small amount of
metadata needed for plugin session values, observation provenance and future compaction.
Full typed assistant messages preserve provider replay data and tool-call/result
pairs. The final assistant reply is included; exporting only the last model
request would omit that reply.

Compaction replaces the working context with its new summary and selected
messages. Subsequent summaries replace earlier ones. The discarded raw history,
old requests and old execution events do not enter the snapshot. Runtime owners
also release discarded context; current-turn result buffering may retain it until
that turn ends. Caller-held results and earlier snapshots remain independent
owners of their data. Compaction cannot revive a turn it previously discarded.

The configured model, system instructions, tool definitions and plugin instances
are provided by the new `Agent`. Static system instructions do not accumulate
when importing state. Provider replay data retains its original identity and an
incompatible model binding fails explicitly. Generation and output settings are
provided for each new turn. Python validators and pending output contracts are
not imported. Approval grants and plugin counters belong to the live session;
new sessions evaluate their current approval policy again.

A conversation snapshot must contain complete tool pairs and valid resources.
The reader ignores fields it does not know, see [stored documents](#stored-documents).

## Independent continuations

```python
a = await agent.run("Explore approach A.", state=next_state)
b = await agent.run("Explore approach B.", state=next_state)
```

The input snapshot is unchanged. Each continuation owns separate mutable runtime
containers and returns its own state. No fork object, parent archive or implicit
merge is involved.

## Image assets and memory

Inline images are normalized to `ImageReference(AssetRef(...))` values. Use
`await session.assets.put(data, media_type="image/png")` when screenshot bytes
are already available, and `await session.assets.read(ref)` to read verified
bytes while the session is open. Import `ImageReference` from `harnessed.models`.
Only selected images are resolved for model transport after compaction and budget
checks. The encoded-image cache is bounded to 16 MiB and 256 entries.

A snapshot includes the bytes of every image referenced by its retained context.
JSON encodes those bytes as Base64; there are no additional asset directories.
Size and SHA-256 are validated on import. Closing the originating session or
compacting it later cannot invalidate an earlier snapshot. HTTP(S) image URLs
remain external references; Harnessed does not download them automatically.
Explicit `File(path)` and `Image(path)` attachments still read caller-selected
files. Explicit filesystem or shell tools retain their own I/O behavior.

The optional `ToolOutputPreview` plugin uses session-local memory for large textual outputs.
Snapshots include retained spill references and contents. Summaries conservatively
retain active spill dependencies; their explicit count/byte quotas still apply.
Expired references remain unavailable. Session-owned text and image resources are
released when their live owner closes; exported snapshots own their bytes.
These limits are not a total process memory limit: active provider requests,
caller-held snapshots, results and un-compacted context also consume memory.

## Submit, steer and observe

```python
first = await session.submit("Inspect the project.")
second = await session.submit("Then write a summary.")
print((await first.result()).text)
print((await second.result()).text)
```

`submit()` acknowledges admission to the in-memory inbox and returns a
`RunHandle[T]`: a reference to one queued, executing or completed run, rather
than to the whole session. It exposes `id`, `done()`, `result()` and `cancel()`;
it has no event iteration or `aclose()`.

Use `run()` when you only need to await the result immediately. Runs execute in
queue order. Cancelling a result waiter does not cancel the queued or executing
run. Repeated waits return the same result and validated output. Closing the
session fails unfinished live handles with `SessionClosed`.

When a turn fails with an exception, such as a model provider error or a raising
plugin observer, its handle raises that error. The failure also discards every
queued run: each is recorded as `InboxRemovedEvent(reason=DISCARDED)`, its handle
raises the same error, and none of them executes later. Submit them again once
the cause is fixed. A failed commit is the exception: the session rejects further
appends and keeps its queue in the last stored checkpoint, see
[when a commit fails](#when-a-commit-fails).

`await handle.cancel()` explicitly targets this run. A queued run is discarded;
an active turn is aborted and its cleanup is drained. Other queued runs remain
and continue automatically after an active cancellation. Repeated cancellation
of a completed run is harmless. Cancelling the cancellation waiter does not
withdraw its accepted operation. `session.stream()` opens a `RunStream[T]`,
which extends `RunHandle[T]` with live event iteration and observation cleanup
inside its context; see [streaming](streaming.md).

`steer(text)` adds input to the next step of an active turn, or starts a new turn
while idle. `append_message(UserMessage(content))` appends quiet background for subsequent model
requests without starting work. `observe(observation)` buffers the latest pending snapshot per source until
the next step records it. Unrecorded observations are not exported. Use these
operations from hooks as described in [context](context.md).

Applications may choose any message ID except `system`, which the system prompt
uses. Submitting, steering, appending or observing a message with that ID raises
`ValueError` before admission. An ID never changes what a message is: a message
with an ID such as `compaction:2` stays an ordinary message.

## Read results and usage

```python
async with agent.session() as session:
    result = await session.run("Inspect the project.")

    print(result.usage.total_tokens)  # this turn
    print(session.usage.total_tokens)  # this session, without children
    print(session.tree_usage.total_tokens)  # with recorded child sessions
    print(session.model_request_count)  # model calls, including failed ones

    pages = list(session.plugin(Navigation).pages)
```

The object passed to `plugins=[...]` is a recipe. Each session builds its own
activation from it, so data a plugin collects lives on the activation and never
appears on the recipe. `session.plugin(Navigation)` returns that activation with
its type. When a session mounts the same class twice, pass the recipe to select
one: `session.plugin(primary)`. It raises `LookupError` unless exactly one
activation matches, for example while the plugin waits for a dependency.

Copy what you need before leaving the `async with` block. `PluginState` is
released when the session closes, and `session.plugin()` then raises
`SessionClosed`. A restart creates a new activation with empty state, so call
`session.plugin()` when you need the value instead of keeping the reference
across turns. The usage properties stay readable after closing.

## Control a live run

```python
from harnessed.models import UserMessage

handle = await session.submit("Investigate the outage.")
await session.pause()
await session.append_message(UserMessage("Checks passed."))
await session.resume()
result = await handle.result()
await session.wait_until_idle()
```

`pause()` waits for a whole model/tool step. `resume()` continues the same open
session. `stop()` completes the current step and ends the turn;
`abort()` cancels activity, drains cleanup and closes outstanding calls. Both
return the live session to idle. Queued runs are discarded unless
`keep_inbox=True`; retained inputs start separate turns. A failing turn discards
queued runs the same way. `wait_until_idle()` also
waits through a pause. Driver hooks cannot wait for their own control boundary.

Concurrent `aclose()` calls share cleanup. Cancelling a close waiter does not
cancel cleanup for other callers. Live processes and connections are released
once. Persisting a conversation does not preserve external workspace state,
background shell commands or Python execution stacks.

## Set limits on an agent

Configure ceilings once on the agent. Each new user turn gets a fresh allowance,
even when you reuse the agent or continue a conversation in the same session.

```python
from harnessed import Agent, FinalStepPolicy, Limits
from harnessed.plugins import BudgetHints, Subagents

coordinator = Agent(
    model=model,
    limits=Limits(
        max_steps=50,
        token_budget=100_000,
        timeout_seconds=600,
        final_step=FinalStepPolicy.SUMMARIZE,
    ),
    plugins=[
        BudgetHints(warn_at=0.80, summarize_at=0.95),
        Subagents({"research": researcher}, max_parallel=10),
    ],
)
result = await coordinator.run("Investigate the competitors")
```

The 100,000 tokens cover input and output for the coordinator and all its
[delegated sessions](subagents.md#limits-and-concurrency), including nested work
and automatic context compaction. The 50 steps and 600 seconds apply to the
coordinator's turn. The timeout includes time spent waiting for tools or
delegations and returns `TurnOutcome.TIMEOUT` after interruption cleanup. It
counts active time only: a paused turn spends none of it, and a turn reopened
after a restart continues with what is left, however long the session was
closed.

A reopened turn keeps the timeout it started with; a changed `Limits` applies to
the turns that start afterwards. A run can tighten the ceilings with
`max_steps=` and `token_budget=`, but not raise them. For a step limit that a
run may raise, set `default_steps` instead of `max_steps`; see [turn
limits](../reference/sdk.md#turn-limits).

`BudgetHints` is optional. With the settings above, each ordinary request after
80% consumption receives a reminder with the approximate remaining tokens. At
95%, the coordinator has up to 5,000 tokens left for the input and output of one
final request. Descendants cannot spend that reserve.

If an ordinary request no longer fits, the coordinator can switch to the final
request early. It asks for findings, unfinished work and uncertainties in plain
text. The runtime blocks tool execution and skips structured output validation.
The result carries `TurnOutcome.TOKEN_BUDGET` and `completed=False`. Read
`result.text` for the partial answer. The reminders appear only on model
requests and stay out of conversation history.

Both budget and step summaries append their instruction at the end of the
request and keep application tool definitions in place for
[prompt caching](tools.md#prompt-caching). The input estimate still includes
those definitions, even when the provider serves them from cache.

With `Limits` or `BudgetHints`, the runtime estimates the prepared prompt,
reserves room for the request and caps generation at the remaining allowance. An
explicit smaller generation cap still applies. In-flight estimates are released
when a request ends and provider usage is charged once.

Estimates can differ from provider tokenization. A response can overshoot the
allowance, and even a reserved summary needs enough room for its input. When
that input cannot fit, the turn stops without another request. A standalone
per-run `token_budget=` is checked between steps.

Inspect `session.token_budget` or `event.session.token_budget` in a hook.
It returns `None` for unbounded turns or an immutable `TokenBudget` from
`harnessed.sessions` with `limit`, `spent`, `reserved` and `remaining`.
The snapshot describes the tightest allowance along the delegation path.
`reserved` counts outstanding requests. A final-response reserve is available
to the owning agent and excluded from its children's allowance.

## Step progress and a reserved summary

`PreStep`, `DecideStep` and `PrepareRequest` expose `step`. For bounded turns,
`event.budget` is a `StepBudget` with the effective limit and final-step policy.
`remaining_steps` includes the current step. `last_tool_step` accounts for any
reserved summary. Budget hints can skip unbounded turns.

```python
from harnessed import Plugin, hook
from harnessed.hooks import Next, PrepareRequest
from harnessed.models import ModelRequest, UserMessage


class StepBudgetHints(Plugin):
    @hook(PrepareRequest)
    async def _remind(self, event: PrepareRequest, next_: Next[ModelRequest]) -> ModelRequest:
        request = await next_()
        if event.budget is not None and event.step == event.budget.last_tool_step:
            request = request.append_message(UserMessage("This is your last step with tools."))
        return request
```

`Limits` accepts `final_step=FinalStepPolicy.SUMMARIZE`.
This reserves the last step for a text summary with `TurnOutcome.MAX_STEPS`
and `completed=False`. The token allowance still applies. See the
[SDK reference](../reference/sdk.md#turn-limits).

## Application-owned audit

Use `session.subscribe()` or event hooks to write a complete audit externally.
Subscriptions receive execution events in admission order; `transient=True` also
includes live notifications. Start the consumer before work begins. Consumers
with a full buffer are disconnected with `StreamOverflow`; they do not stop the
producer. Already returned `RunResult.events` remain available to their caller.

`session.events`, `session.turns` and request lookup describe the current turn's
execution buffer, which is released after terminal delivery. After reopening,
event buffers and request lookup contain only activity since opening. Read
`turn.steps` for step outcomes, `step.response` for the assistant message and
`turn.completed_tools` for finished calls and their statuses across a restart.

`session.messages` exposes retained working context. Compaction can clear
`session.last(Event)`. Use an external audit for historical inspection. [Event
extensions](events.md) remain available for typed application records; custom
audit events do not automatically become conversation state.
