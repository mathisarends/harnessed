# Conversations, persistence and explicit state

`Agent` holds reusable configuration. `Agent.session()` opens a live conversation;
`SessionState` is an immutable value that your application can save and inject
into another session. Harnessed does not store anything itself. Sessions are in
memory, and the application decides where their state goes by passing a
`SessionStore`: two methods, `read` and `write`, against its own database or
files. Harnessed decides when to write, what to write and how to reopen.

A persisted session has two parts. The **snapshot** (`SessionSnapshot`) is the
session at its last rest point: the closed conversation, its controls and queued
inputs. The **journal** is the append-only sequence of `JournalEntry` values
recorded since then: inputs, model requests, tool calls and their results, one
entry per durable event. A store writes each entry once and replaces the
snapshot only when a new one arrives. Reopening loads the snapshot and replays
the journal, the same way a database recovers from its last checkpoint and its
write-ahead log.

## Persist sessions with a store

```python
from harnessed import Agent
from harnessed.sessions import SessionCommit, SessionStore, StoredSession


class PostgresSessions(SessionStore):
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def read(self, session_id: str) -> StoredSession | None:
        async with self._pool.acquire() as db:
            snapshot = await db.fetchval("SELECT snapshot FROM sessions WHERE id = $1", session_id)
            if snapshot is None:
                return None
            rows = await db.fetch(
                "SELECT body FROM journal WHERE session = $1 ORDER BY sequence", session_id
            )
            return StoredSession(snapshot, [row["body"] for row in rows])

    async def write(self, commit: SessionCommit) -> None:
        async with self._pool.acquire() as db, db.transaction():
            await db.executemany(
                "INSERT INTO journal VALUES ($1, $2, $3) ON CONFLICT DO NOTHING",
                [(commit.session_id, entry.sequence, entry.to_json()) for entry in commit.journal],
            )
            if commit.snapshot is not None:
                await db.execute(
                    "INSERT INTO sessions VALUES ($1, $2) "
                    "ON CONFLICT (id) DO UPDATE SET snapshot = excluded.snapshot",
                    commit.session_id,
                    commit.snapshot.to_json(),
                )


sessions = PostgresSessions(pool)
agent = Agent(model=model, instructions="Include source URLs.")

async with agent.session(id="voyager", store=sessions) as session:
    await session.run("Compare the Voyager missions.", max_steps=20)

# A later request or process continues the same conversation.
async with agent.session(id="voyager", store=sessions) as session:
    await session.run("Explain their different trajectories.")
```

A session opened with `id=` and `store=` reads that ID once. When the store holds
it, the session reopens from the stored snapshot and journal, including a paused
or interrupted turn; otherwise it starts fresh under that ID. Without `id=` the
session gets a fresh ID and nothing is read. Key your rows by
`commit.session_id`. Harnessed never opens, closes or retries an
application-owned repository, pool or transaction.

`read` returns a `StoredSession(snapshot, journal)` of documents: each is a
JSON-compatible dict, a JSON string or JSON bytes, exactly as `to_dict()` or
`to_json()` produced it. List the journal in sequence order. Entries recorded
before the snapshot are skipped, so a store may keep them as an audit trail or
delete them once a newer snapshot is stored. A journal with a gap after the
snapshot, a document of another session or an invalid document fails the open
with `SessionFormatError`.

`write` receives each `SessionCommit`. Insert every journal entry keyed by
session and sequence, ignoring one that is already stored, and replace the
snapshot when the commit carries one, in one transaction. The
[journal example](https://github.com/mathisarends/harnessed/blob/main/examples/applications/23_journal_commits.py)
uses SQLite tables and the
[file example](https://github.com/mathisarends/harnessed/blob/main/examples/applications/16_session_commits.py)
a snapshot file plus an append-only JSONL journal per session.

Without a store, nothing is written and `flush()` does nothing. `state=` then
continues an in-memory value: a terminal `SessionState`, or the
`SessionRecovery` that `session.recovery()` captures on demand, also while a
turn is running or paused. A recovery value reopens under its own `session_id`;
passing a different `id=` raises `ConfigError`. With a store, sessions reopen by
ID: `state=` accepts only a `SessionState` for an ID the store does not hold, for
example to import a conversation, and is otherwise rejected with `ConfigError`.

### What a commit contains

Each `SessionCommit` carries the journal entries recorded since the previous
commit and, when the session reached a new rest point, its new snapshot:

| Member | Meaning |
| --- | --- |
| `session_id` | The session the commit belongs to |
| `journal` | New `JournalEntry` values, at least one, with contiguous sequences |
| `snapshot` | The new `SessionSnapshot`, or `None` while it is unchanged |
| `next_sequence` | The sequence the next entry will receive |

A commit carries a snapshot when the conversation state differs from the
previous written snapshot: with the session's first commit, at turn end, after
idle compaction and after idle changes such as `append_message()`. Commits inside
a turn and idle input admission carry only journal entries.

A snapshot's `sequence` is the position of the first entry that follows it. Its
`state` holds the history, retained images and spill text; `seed` holds the
queued inputs, approval grants and pending approval requests; `control` holds
the session controls. While a turn runs, the snapshot stays the one taken when
the turn started, so a store writes it at most once per turn. Each entry's
`record` is a built-in durable event, a `JournalExtension` for an application
event, or a `JournalRequest` for a model request. An entry carries the images
and spill text first stored with it, so every resource is written once, either
with a snapshot or with one entry.

A model request lists every message it sends, so the journal stores it as a
`JournalRequest`: a message equal to one in the turn's snapshot state, or to
one in an earlier request of the same turn, is stored as its ID. A message that
a `PrepareRequest` hook or compaction changed is stored in full, so replay
rebuilds exactly the request the model received. `recovery.events` always
holds the complete `Model.RequestedEvent`. A store therefore writes an amount of
data per turn that depends on that turn, not on the conversation before it.

### When commits arrive

Commits are written inline at durability barriers, and the session waits for
`write` before it continues: input admission/removal, model request intent, tool
execution intent and receipts, reviewed tool results, turn completion, controls,
approval changes, feature-owned instruction state, compaction and custom durable
events. Thus an awaited `run()` has written its final reply, and `pause()` waits
for the completed step's commit. Model and tool execution happens between commits,
so keep database transactions inside `write` and outside model calls.

`write` runs inside log admission: the session holds its admission lock until it
returns. It may read the session, for example `session.recovery()`, `messages`
or `events`, but it must not write to or flush its own session. A call such as
`flush()`, `emit()`, `append_message()` or `steer()` from `write` raises
`SessionStateError`, which fails the commit like any other store error. Harnessed
cannot detect tasks that `write` spawns: such a task waits until `write` returns,
so awaiting it from `write` deadlocks the session.

By default a write may take as long as it needs, and cancelling a waiter does not
interrupt it: abort and close wait for the write in progress. If the caller
cancels `submit()` during its input commit and the commit succeeds, the session
runs the accepted input even though the caller receives no handle. Pass
`commit_timeout_seconds=` to `agent.session()` to bound each write. When the
deadline expires, `write` is cancelled and the commit fails with `CommitTimeout`
from `harnessed.errors`, following the failed-commit path below. Subagent
sessions share their parent's deadline. Choose a deadline that leaves room for
storing large snapshots.

Other durable events, such as `Tool.ProgressEvent`, are collected and travel with
the next barrier, `await session.flush()` or close. Text/reasoning deltas and
tool-argument previews are `TransientEvent` values: they never enter a snapshot
or a journal entry. The assembled assistant message, including a captured
interrupted partial reply, is recorded as one durable event. Custom `DurableEvent`
values are barriers and await a commit for each emitted event; declare a custom
`TransientEvent` for frequent UI-only progress.

Subagent sessions write through their parent's store, each under its own
`commit.session_id`. A session's first commit always carries its snapshot, and a
child's `commit.snapshot.state.parent.parent_session_id` links it to its parent,
for example to fill a `parent_id` column when the snapshot row is first written.

### When a commit fails

An exception raised by `write`, or `CommitTimeout` after an expired
`commit_timeout_seconds`, reaches the waiting `run()`,
`RunHandle.result()` or stream iterator. The session then rejects further
admissions with the same error, cancels active work for cleanup and does not
retry. Controls such as `abort()` that need a commit raise the same error, while
closing the session still completes. A failed input commit therefore prevents the
input from running, and a failed model or tool intent commit prevents its execution. Applications map these
exceptions to their HTTP, SSE, WebSocket or job-status API. Resolve the storage
failure and reopen the session by its ID; the uncommitted turn is lost rather
than half-applied.

A lost acknowledgement can leave the client uncertain even when the database
committed. Reopen and reconcile using application IDs rather than blindly
rerunning external actions. Harnessed does not coordinate concurrent writers:
serialize execution for each conversation through your job runner or ownership
mechanism, and use the repository's own revision or lock if two workers can race.

### Commit application changes atomically

`entry.record` is typed, so `write` can map domain rows from the same commit:

```python
for entry in commit.journal:
    position = entry.sequence  # Conversation-local, zero-based event position.
    record = entry.record  # Built-in event, JournalExtension or JournalRequest.
```

`journal` contains all new durable events since the previous commit, in order.
Sequences are contiguous and end before `commit.next_sequence`. They include
events that compaction removes from working history. Reopening does not write
old entries again; recovery repairs can record new ones. Importing a terminal
`SessionState` does not synthesize historical entries.

To keep domain messages and recovery state consistent, write the mapped rows
with the journal and snapshot in one application-owned transaction:

```text
BEGIN
  Insert or upsert mapped message/domain rows
  Insert the journal entries
  Upsert the snapshot, if the commit carries one
COMMIT
```

Return only after commit. If the transaction raises, all writes roll back and
the session stops as described above. Separate writes before `session.run()` are
not automatically enrolled.

The executable
[atomic store example](https://github.com/mathisarends/harnessed/blob/main/examples/applications/_atomic_commits.py)
maps `Inbox.AddedEvent` to an accepted user message and `Message.AssistantEvent` to
an assistant message. `Message.UserEvent` also records an admitted input during
execution, so treating both input events as separate domain messages would
create duplicates. Applications choose their own projections, metadata and
final/draft-message semantics; an assistant event can be an intermediate tool
reply. Stable message IDs support application upserts. The
[repository](https://github.com/mathisarends/harnessed/blob/main/examples/applications/_atomic_repository.py)
uses a real SQLite transaction for this offline example, with no SDK imports.
Run `uv run python -m examples.applications.18_atomic_commits`. No database driver,
Unit-of-Work abstraction or web-framework integration is added to Harnessed.

The domain rows are a projection of the journal; the journal and the snapshot
remain the recovery state.

### Stored documents

Snapshots and journal entries are frozen, Pydantic-validated dataclasses. A
store only needs their encodings:

```python
document = commit.snapshot.to_dict()  # JSON-compatible dict for a JSONB column.
text = entry.to_json()  # Or a canonical JSON string for a text column.
```

`SessionSnapshot`, `JournalEntry`, `SessionRecovery` and `SessionState` each
have `to_dict()`, `from_dict()`, `to_json()` and `from_json()`. They perform no
I/O and need no plugin catalog. Missing required fields, unsupported versions and
invalid built-in events raise `SessionFormatError`. Store `snapshot.version`
beside the document if your schema needs to select rows by format. Serialization
is synchronous; offload large snapshots in async stores.
The [typed document example](https://github.com/mathisarends/harnessed/blob/main/examples/applications/17_typed_documents.py)
keeps JSONB-style documents in a
[repository](https://github.com/mathisarends/harnessed/blob/main/examples/applications/_conversation_repository.py)
free of SDK imports and fills plain columns from the typed commit.

`SessionRecovery` is what a session reopens from, captured by
`session.recovery()` and decoded by `StoredSession.recovery()`:

| Member | Meaning |
| --- | --- |
| `snapshot` | The `SessionSnapshot` the session reopens from |
| `journal` | The `JournalEntry` values after the snapshot, with at most one open turn |
| `session_id` | The snapshot's session ID |
| `state` | The snapshot's terminal `SessionState` |
| `events` | The journal's records as events, with model requests resolved |
| `assets` / `files` | Resources held by the snapshot and the journal |
| `version` | Current recovery format, `Literal[8]` |

For example, `recovery.state.history[i].message` is the SDK's typed message
union. Narrow with `isinstance(message, UserMessage)` from `harnessed.models`.
The snapshot state may be compacted and excludes an open turn; it is not a
complete application message archive. Your domain messages remain
application-owned.

Snapshots embed the bytes of retained images and spilled text. Keep large
attachments in application storage when the document size matters.

Custom durable events become `JournalExtension(tag=..., data=...)` values.
Their recursively immutable JSON payload is the explicit application-defined
boundary. Documents preserve extensions without registering or importing plugins.
When reopening, Harnessed validates each extension against the agent's explicitly
registered event class before starting execution. Unknown tags and invalid
application payloads fail restoration. Built-in events retain their concrete
Python types throughout storage and restoration.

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
completed steps, limits, queued inputs and active approval grants. Reopening keeps
it paused until `resume()`; committed tools are not replayed. Live result handles,
Python stacks, plugin counters, processes and connections do not survive closure.
Closing an unpaused session still aborts and cleans up its unfinished work.

After an unexpected interruption, reopening repairs incomplete model calls and
tool batches before starting work. An active interrupted turn is ended as aborted.
An interrupted tool's external outcome may be unknown; it is not automatically
executed again. Pending approval waiters are interrupted rather than resurrected.
Register the same custom event classes and explicitly supply validators for
pending structured work with
`agent.session(id=..., store=..., restore_outputs=[YourOutputTypeOrContract])`.
Restoration matches validator identity and schema; stored JSON never imports
Python code.

To create an independent branch, open the recovery value's terminal
`recovery.state` under a new ID.

### Read compatibility and offline migration

The SDK reads the following released document versions. Writers always emit
the current version of each document.

| Document | Readable versions | Written version |
| --- | --- | --- |
| Complete recovery (formerly a full checkpoint) | 5, 6, 7, 8, 9 | 9 |
| Session snapshot | 1, 2, 3 | 3 |
| Journal entry | 1, 2, 3, 4 | 4 |
| Conversation state | 4, 5, 6 | 6 |
| Standalone audit-event envelope | 9, 10, 11, 12 | 12 |

For session documents, use `from_json()` or `from_dict()`. These readers
apply consecutive upcasters in memory and validate the current result, including
nested SDK documents. A store that returns snapshot and journal documents via
`StoredSession` uses the same readers. Opening current-format data takes the
ordinary typed JSON validation path. Reading performs no storage writes.
Decode standalone audit envelopes with the session's event registry.

Harnessed 0.36.0 opens sessions and audit events written by 0.35.0 directly.
Older requests leave tool choice to the model, and older policy events have
no denial reason. Upgrade session and audit readers before writers, and retain
pre-upgrade data for rollback. A split store can read supported journal versions
in the same session. See the [0.36.0 upgrade notes](../../CHANGELOG.md#upgrade-from-0350).

Harnessed 0.35.0 opens sessions and audit events written by 0.34.1 directly.
Model identity and one-hour cache usage default to unknown in older documents.
Upgrade readers before writers and retain pre-upgrade data for rollback. Split
stores can reopen a snapshot and journal entries written by different supported
versions. See the [0.35.0 upgrade notes](../../CHANGELOG.md#upgrade-from-0341).

Harnessed 0.34.0 reads session and audit data from 0.33.0 using the existing
document versions. Reopen with `agent.session(state=...)` or with `id=` and
`store=` as before. In a staged rollout, upgrade session and audit readers
before writers. A 0.33.0 reader expects assistant message content to be a
string and rejects the arrays written for multipart messages. Keep a copy of
the pre-upgrade data for rollback. See the
[0.34.0 upgrade notes](../../CHANGELOG.md#upgrade-from-0330).

Harnessed 0.33.0 opens sessions written by 0.32.1 directly. A runner from
`host.bind(agent)` accepts the same `state=`, `id=` and `store=` arguments as
the standalone agent. Choose where to open a session based on the services it
needs. See the [0.33.0 upgrade notes](../../CHANGELOG.md#upgrade-from-0321).

Sessions written by Harnessed 0.31.0 open directly in 0.32.0. Upgrade session and
standalone audit-event readers before switching writers to 0.32.0. The earlier
reader rejects the added fields in tool results, tool messages and recorded
tool definitions when those fields are present. The document versions stay
the same. See the [upgrade notes](../../CHANGELOG.md#upgrade-from-0310).

To reopen a full checkpoint written by Harnessed 0.28, pass the decoded value
directly to `agent.session(state=...)`. For example, if the saved turn was paused:

```python
from harnessed.sessions import SessionRecovery

async with agent.session(state=SessionRecovery.from_json(old_checkpoint_json)) as session:
    await session.resume()
    await session.wait_until_idle()
```

Sessions already stored by 0.29.x need no migration. Open them with
`agent.session(id=conversation_id, store=store)` and the SDK will decode the
snapshot and journal.

For an offline database migration, decode the checkpoint once as `recovery`.
Use `recovery.to_json()` for a single-document destination. For a store with
separate records, write `recovery.snapshot.to_dict()` and each entry's
`to_dict()` from `recovery.journal` under `recovery.session_id`. Preserve the
journal sequence numbers and write both in one application-owned transaction
guarded by the revision you read. Reopen by ID with `store=`.

If you stored a split `SessionExecution` document in 0.28.0, use that version
to load it and its matching `SessionState`. Export the full checkpoint with
`SessionCheckpoint.from_parts(state, execution).to_json()` and pass that JSON
to the current `SessionRecovery` reader. The split execution document and the
full recovery document introduced in 0.29.0 both used **6** for distinct formats.
Application event data retains its original payload and is validated by the
registered event class when the agent reopens the session.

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
`session.state()` captures the current idle conversation and rejects an open
turn, paused session, queued input or closing/closed session. A snapshot can be
taken immediately after an awaited single run. Snapshot creation does not call
a model, trigger compaction or write to a storage backend.

Terminal stop, abort, rejection and limit outcomes can also produce state after
local cleanup closes outstanding tool calls. Exporting a paused execution or
pending approval is not supported. A discarded queued run has no executed turn;
its result carries the most recent terminal conversation state when another turn
is active. Queued work is never imported by a conversation snapshot.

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
message. System instructions belong to the `Agent`, and a `SystemMessage` is
rejected. An image given as an `ImageReference` needs its bytes as an
`AssetValue` in `assets=`, and `assets=` holds only the referenced images; an
`ImagePart` URL needs none. An invalid history raises `SessionFormatError`
naming the violated rule.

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

`SessionState.to_json()` and `SessionState.from_json()` use state format **6**.
Unknown versions, unknown fields, incomplete tool pairs and corrupt stored
resources fail explicitly. Old JSONL event logs are not conversation snapshots
and are not automatically migrated. The standalone audit-event codec has its own
versioned envelope.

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
it has no event iteration or `aclose()`. Use `run()` when you only need to await
the result immediately. Runs execute in queue order. Cancelling a result waiter
does not cancel the queued or executing run. Repeated waits return the same
result and validated output. Closing the session fails unfinished live handles
with `SessionClosed`.

When a turn fails with an exception, such as a model provider error or a raising
plugin observer, its handle raises that error. The failure also discards every
queued run: each is recorded as `Inbox.RemovedEvent(reason=DISCARDED)`, its handle
raises the same error, and none of them executes later. Submit them again once
the cause is fixed. A failed commit is the exception: the session rejects further
appends and keeps its queue in the last stored snapshot and journal, see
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

When assigning IDs to user messages, reserve `system` and the `mount-context:`
prefix for agent configuration. Submitting, steering, appending or observing a
message with one of those IDs raises `ValueError` before admission.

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
[delegated sessions](subagents.md#limits-and-concurrency), including nested
work and automatic context compaction. The 50 steps and 600 seconds apply to
the coordinator's turn. The timeout includes time spent waiting for tools or
delegations and returns `StopReason.TIMEOUT` after interruption cleanup.
An independent run can tighten the ceilings with `max_steps=` and `token_budget=`.

`BudgetHints` is optional. With the settings above, each ordinary request after
80% consumption receives a reminder with the approximate remaining tokens.
At 95%, the coordinator has up to 5,000 tokens left for the input and output
of one final request. Descendants cannot spend that reserve. If an ordinary
request no longer fits, the coordinator can switch to the final request early.
It has no tools or structured output and asks for findings, unfinished work
and uncertainties. The result carries `StopReason.TOKEN_BUDGET` and
`completed=False`. Read `result.text` for the partial answer. The reminders
appear only on model requests and stay out of conversation history.

With `Limits` or `BudgetHints`, the runtime estimates the prepared prompt,
reserves room for the request and caps generation at the remaining allowance.
An explicit smaller generation cap still applies. In-flight estimates are
released when a request ends and provider usage is charged once. Estimates
can differ from provider tokenization. A response can overshoot the allowance,
and even a reserved summary needs enough room for its input. When that input
cannot fit, the turn stops without another request. A standalone per-run
`token_budget=` retains the existing step-boundary checks.

Inspect `session.token_budget` or `event.session.token_budget` in a hook.
It returns `None` for unbounded turns or an immutable `TokenBudget` from
`harnessed.sessions` with `limit`, `spent`, `reserved` and `remaining`.
The snapshot describes the tightest allowance along the delegation path.
`reserved` counts outstanding requests. A final-response reserve is available
to the owning agent and excluded from its children's allowance.

## Step progress and a reserved summary

`PreStep` and `PrepareRequest` expose the current `step`. For bounded turns,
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

`Limits` and `StepLimit` accept `final_step=FinalStepPolicy.SUMMARIZE`.
This reserves the last step for a text summary with `StopReason.MAX_STEPS`
and `completed=False`. The token allowance still applies. See the
[SDK reference](../reference/sdk.md#turn-limits).

## Application-owned audit

Use `session.subscribe()` or event hooks to write a complete audit externally.
Subscriptions receive execution events in admission order; `transient=True` also
includes live notifications. Start the consumer before work begins. Consumers
with a full buffer are disconnected with `StreamOverflow`; they do not stop the
producer. Already returned `RunResult.events` remain available to their caller.

`session.events`, `session.turns` and request lookup describe the current turn's
execution buffer, which is released after terminal delivery. They are not an
archive of earlier runs. `session.messages` exposes retained working context;
`session.last(Event)` provides limited recent diagnostics and can be cleared by
compaction. Use snapshots for continuation and an external audit for historical
inspection. [Event extensions](events.md) remain available for typed application
records; custom audit events do not automatically become conversation state.
