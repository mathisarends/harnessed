# Typed events and extensions

Import the event classes you observe from `harnessed.events`. Each name starts
with its domain, such as `Tool` or `Compaction`, and ends in `Event`. Use the
classes in patterns, annotations, `isinstance` and hooks. The terminal
`RunResultEvent` and typed stream unions live in `harnessed.events.stream`.

```python
from harnessed.events import (
    CompactionAppliedEvent,
    CompactionFinishedEvent,
    CompactionStartedEvent,
    ModelAttemptStartedEvent,
    ModelRetryScheduledEvent,
    ReasoningDeltaEvent,
    TextDeltaEvent,
    ToolExecutionStartedEvent,
)

async with session.stream("Inspect the project.") as run:
    async for event in run:
        match event:
            case TextDeltaEvent(text=text):
                print(text, end="", flush=True)
            case ReasoningDeltaEvent(text=text):
                ui.show_reasoning(text)
            case CompactionStartedEvent():
                ui.show_compacting()
            case CompactionAppliedEvent() as applied:
                ui.show_tokens_saved(applied.freed_tokens)
            case CompactionFinishedEvent():
                ui.hide_compacting()
            case ModelRetryScheduledEvent() as retry:
                ui.show_retry(retry.reason, retry.delay_seconds)
            case ModelAttemptStartedEvent():
                ui.hide_retry()
            case ToolExecutionStartedEvent(call_id=call_id):
                ui.show_tool(call_id)
```

The provider may omit the delay. Clear pending UI indicators when leaving the
stream, including cancellation during backoff.

Tags are stable namespaced strings, including `text.delta`, `reasoning.delta`,
`tool.call.requested`, `approval.needed`, `compaction.applied` and `spill.created`.
They do not depend on the Python class name. `EventKind`, closed states and
outcomes such as `TurnOutcome` are also exported directly from `harnessed.events`.
The [event reference](../reference/events.md) lists every built-in event and its
delivery surface. Start with the [minimal stream consumer](streaming.md) and add
cases for the capabilities your application displays. Matching every event is
not required.

## Correlate event lifecycles

A `RecordedEvent` enters the session log during execution. A configured store
receives it in `commit.events` and decides what to keep. Reopening restores
session state without replaying these events. A `TransientEvent` reaches live
listeners only. Either kind can appear on the UI stream. See the *Recorded*
and *On stream* columns in the [event reference](../reference/events.md).

For application tools, distinguish pending calls, human approval, and execution:

```python
from harnessed.events import (
    ApprovalNeededEvent,
    ToolCallFinishedEvent,
    ToolCallRequestedEvent,
    ToolExecutionStartedEvent,
    ToolProgressEvent,
)

async with session.stream("Publish the report") as run:
    async for event in run:
        match event:
            case ToolCallRequestedEvent(call=call):
                ui.tool_pending(call.id, call.name)
            case ApprovalNeededEvent(call=call, reason=reason):
                ui.tool_awaiting_approval(call.id, reason)
            case ToolExecutionStartedEvent(call_id=call_id):
                ui.tool_running(call_id)
            case ToolProgressEvent(call_id=call_id, text=text):
                ui.tool_progress(call_id, text)
            case ToolCallFinishedEvent(call=call, result=result):
                ui.tool_done(call.id, result)
```

The approval UI answers through `session.approvals`; execution starts only after
permission. Denied calls finish without an execution-start notification.

| Activity | Identity | Completion |
| --- | --- | --- |
| Turn | `turn_id` | `TurnEndedEvent` in the execution stream; `RunResultEvent.result.turn_id` on normal UI stream exhaustion |
| Model request | `request_id` | `AssistantMessageEvent` or `ModelRequestFailedEvent` |
| Observed provider attempt | `(retry_kind, retry_group_id, attempt)` with `retry_kind=PROVIDER` | `ModelAttemptFinishedEvent`; unknown provider counts remain `None` |
| Runtime recovery or correction | `(retry_kind, retry_group_id)` | Attempt notifications correlate distinct model `request_id` values within that group |
| Generated message | `message_id`, then `AssistantMessageEvent.message.id` | The accepted or interrupted assistant message, when admitted |
| Tool argument preview | `(message_id, call.index)` / `(message_id, delta.index)` | No paired terminal preview event; the completed assistant message is authoritative |
| Scheduled tool call and its execution | `call.id` / `call_id` | `ToolCallFinishedEvent` for the call; `ToolExecutionFinishedEvent` for execution |
| Approval question | Approval `request_id` | `ApprovalResolvedEvent`; answer through `session.approvals` |
| Applied compaction | `CompactionAppliedEvent.id` | The event itself commits the history projection |
| Compaction attempt | `compaction_id` | `CompactionFinishedEvent`, including discarded, failed and cancelled attempts |

Model request IDs and approval request IDs identify separate activities despite
sharing the field name `request_id`. Preview indexes are local to one generated
message and must not be used alone as session-wide tool identities.

Completion events describe runtime state. A UI consumer may disconnect,
overflow or fail before receiving them, and a failed stream need not emit
`RunResultEvent`. Applications own their local activity state and cleanup;
see [completion and delivery](streaming.md#completion-and-delivery).

## Observe events in plugins

The same classes work with kernel hooks and session subscriptions:

```python
from harnessed import Plugin, hook
from harnessed.events import CompactionAppliedEvent, ModelRetryScheduledEvent


class Telemetry(Plugin):
    @hook(CompactionAppliedEvent)
    def compacted(self, event: CompactionAppliedEvent) -> None:
        print(event.freed_tokens)

    @hook(ModelRetryScheduledEvent)
    def retry(self, event: ModelRetryScheduledEvent) -> None:
        print(event.reason, event.delay_seconds)
```

`TurnEndedEvent` records the turn ID and outcome when the turn ends.
`RunResultEvent[T]` is the terminal UI stream notification carrying the
assembled `RunResult[T]`. Likewise, `ToolExecutionFinishedEvent` records execution
before result review, while `ToolCallFinishedEvent` commits the final result to
history and the UI stream. These remain separate events.

## Model request lifecycle

`ModelRequestedEvent(request, model=info, request_id=...)` records the final
submitted snapshot after request hooks, output configuration and compaction,
alongside the selected `ModelInfo`. Effective generation settings are part of
the request; the selected model is event metadata, not a request override. It
marks a Harnessed model invocation, rather than an individual HTTP transport
attempt.

Harnessed assigns a fresh UUID to every invocation, including retries after a
context limit. `AssistantMessageEvent` and response `ModelUsageRecordedEvent`
carry that same `request_id`. Compaction usage has
`purpose=UsagePurpose.COMPACTION` and [autopilot](autopilot.md) decisions have
`purpose=UsagePurpose.DECISION`, both without a response request ID. Read `model` for
the serving `ModelInfo`. It can be `None` when the model is unknown.

Every request closes exactly once with an assistant message, including an
`interrupted=True` partial response, or `ModelRequestFailedEvent`. Its
`ModelRequestOutcome` is `FAILED`, `CANCELLED` or `CONTEXT_EXCEEDED`. A request
observer that fails after the start was committed also produces a failure.
Completion writes drain cancellation before runtime cleanup proceeds.

A partial assistant message is already the request's completion; there is no
additional `ModelRequestFailedEvent` for that same request. Conversely, a failure
record does not imply that the whole turn cannot continue. A context-limit retry
can start a new step and a new request after compaction. Inspect the turn result
separately to determine its final outcome.

Transport retries inside the provider SDK remain inside one Harnessed request.
Observed attempts have transient diagnostics; they do not create additional
`ModelRequestedEvent` snapshots. Runtime context recovery and output
correction create new requests whose retry metadata links them to the
preceding request. See [model and retry activity](streaming.md#model-and-retry-activity)
for counters, separate retry kinds and missing provider telemetry.

Plugins can inject `SessionLog` from `harnessed` and call `log.request(id)` to
retrieve the submitted snapshot, or `log.request_finished(id)` to inspect its
completion. Recovery closes orphan requests as cancelled before repairing
their turn.

`ObservationsIncludedEvent(request_id, observations)` records the observation
messages actually present after request transformation. It follows the request
event even when the tuple is empty. Each `IncludedObservation` carries its source,
refs, originating turn and step, and message ID. The receipt covers the complete
text/image snapshot; see [observation delivery](context.md).

Compaction start/finish and model attempt/retry notifications are also public
typed events. Their activity records are transient; successful compaction remains
a recorded `CompactionAppliedEvent`. See [compaction activity](compaction.md#display-compaction-activity)
and [model retry activity](streaming.md#model-and-retry-activity) for correlation,
outcomes, unknown provider counters and cancellation semantics.

## Tool lifecycle

For an application asking whether a tool is finished, observe
`ToolCallFinishedEvent`. It includes the complete `call` and final `result`, also
when policy denied the call or recovery supplied an interruption error.

| Event | Meaning | Recorded | UI stream |
| --- | --- | --- | --- |
| `ToolCallGenerationStartedEvent` | The model began generating a call preview; no scheduling or execution yet | No | Yes |
| `ToolCallRequestedEvent` | A complete call was accepted for scheduling, before policy checks | Yes | Yes |
| `ToolExecutionStartedEvent` | Execution is about to be invoked, after policy permits it | Yes | Yes |
| `ToolExecutionFinishedEvent` | Raw execution output is safely recorded, before result review | Yes | No |
| `ToolCallFinishedEvent` | The final reviewed and limited result is committed in model order | Yes | Yes |

`ToolArgumentsDeltaEvent` updates the generation preview and `ToolProgressEvent`
reports progress. Neither is a completion signal. UI request and completion
events are the same immutable objects recorded in the session log. Structured
output control calls remain hidden from the application tool UI.

Successful calls proceed from request through execution to completion. Denied
calls skip execution. Recovery never publishes an unreviewed execution receipt as
a final result or repeats a tool to recover its output.

Each execution start has exactly one `ToolExecutionFinishedEvent`, including
timeouts and cancellation. Its result uses `ToolStatus.TIMEOUT` or
`ToolStatus.CANCELLED` for those outcomes. Recovery writes a receipt with
`ToolStatus.UNKNOWN` for an unfinished execution, including an execution whose
call was never saved. `ToolExecutionStartedEvent.retryable` records whether the
tool was readonly or idempotent when the execution started.
`log.execution_pending(call_id)` reports a start awaiting its receipt.

A call that a [running tool makes](code-mode.md#call-tools-from-your-own-tool) has the
same lifecycle. Its `ToolCallRequestedEvent` and `ToolCallFinishedEvent` name the
calling tool in `parent_call_id`, which is `None` for calls of the model.

## Compaction records

`CompactionAppliedEvent` enters the session log and the UI stream.
Its `id` identifies the applied compaction, `through` selects the history prefix,
and `before_tokens` / `after_tokens` describe the estimated request size change.
It is emitted only after a useful summary has been validated and committed.
Skipped, failed and non-reducing attempts do not produce this event. Summary
usage can still be recorded with `UsagePurpose.COMPACTION`.

`CompactionStartedEvent` and `CompactionFinishedEvent` describe the live attempt
and share `compaction_id`. On success, `CompactionAppliedEvent.id` equals that
identity and the applied record precedes the finish. A failed or discarded
attempt can finish without an applied record. Start and finish are transient.
The session records the applied event. See
[compaction activity](compaction.md#display-compaction-activity) for outcomes.

## Declare application events

List event classes once in the plugin's `emits` tuple. Consumers import them
from their module and match them alongside built-in events in the ordinary stream.

```python
from harnessed.events import TextDeltaEvent
from training.events import EpochCompletedEvent, ProgressEvent

async with session.stream("Train the model") as run:
    async for event in run:
        match event:
            case EpochCompletedEvent(epoch=epoch):
                print("Completed epoch", epoch)
            case ProgressEvent(percent=percent):
                print("Training", percent)
            case TextDeltaEvent(text=text):
                print(text, end="")
```

In `training/events.py`, define ordinary module-level classes. `@event`
creates a frozen dataclass with a validated `Literal` discriminator and its
matching default. Give each tag a stable, dot-separated `StrEnum` value.
`TransientEvent` carries a live notification. `RecordedEvent` also enters the
session log.

```python
from enum import StrEnum

from harnessed import event
from harnessed.events import RecordedEvent, TransientEvent


class TrainingEventKind(StrEnum):
    PROGRESS = "training.progress"
    EPOCH_COMPLETED = "training.epoch.completed"


@event(TrainingEventKind.PROGRESS)
class ProgressEvent(TransientEvent):
    percent: float


@event(TrainingEventKind.EPOCH_COMPLETED)
class EpochCompletedEvent(RecordedEvent):
    epoch: int
```

In `training/plugin.py`, import the classes and emit their instances.

```python
from harnessed import Inject, Plugin, ToolContext, tool

from .events import EpochCompletedEvent, ProgressEvent


class Training(Plugin):
    emits = (ProgressEvent, EpochCompletedEvent)

    @tool(readonly=True, description="Simulate one epoch of training.")
    async def train(self, *, ctx: Inject[ToolContext]) -> str:
        await ctx.emit(ProgressEvent(percent=50.0))
        await ctx.emit(EpochCompletedEvent(epoch=1))
        return "Done"
```

Hooks and patterns use the classes directly, such as `@hook(ProgressEvent)`.
Subclasses inherit their parents' event classes and can declare additional
ones.

The class pattern identifies an event type. If evaluation also reports
progress, give it its own class and tag, such as `evaluation.progress`. If two
plugins share the same class, a pattern matches the events of both. Include a
source identifier in the payload when callers need to distinguish individual
producers of the same type.

`@event` adds the `type` field at runtime, so type checkers read `event.type`
as `str`. Use class patterns to narrow events. To give the discriminator its
`Literal` type statically, declare the field yourself instead of using `@event`,
as `RuleTriggeredEvent` in `harnessed.plugins.rules` does.

`await ctx.emit(event)` and `await session.emit(event)` admit execution records
or publish transient notifications through the event catalog. Custom events also
reach that turn's UI stream. Recorded events appear in current-turn buffers
and returned results; transient notifications are live only. Neither surface
creates an archive. Applications subscribe or use hooks to save a complete audit.
Custom audit records are excluded from conversation snapshots.

The Agent collects declarations before runtime startup. `session.mount(plugin)`
registers types before setup. Catalogs are isolated between sessions. A tag
belongs to one class at a time. When an `async with session.mount(...)` block
ends or `SessionMounts` unmounts a plugin, its classes are released, so a new
version of the class, such as one from a reloaded extension, can declare the
same tag. Reopening a session or importing a conversation snapshot does not
require the declarations of earlier events.

Different classes cannot share a tag. Mutable dataclasses, missing Literal tags
and subclasses of built-in event kinds are rejected. Use scalar values, tuples and immutable nested dataclasses for payloads.
Custom records are application data; they do not change the core turn/control
state machine or become model messages automatically.

## Discriminated unions and JSON

Pydantic supplies validation and schemas without requiring BaseModel events:

```python
from pydantic import TypeAdapter
from harnessed.events import LogEvent
from harnessed.events.stream import StreamEvent

from training.events import EpochCompletedEvent, ProgressEvent

type TrainingEvent = LogEvent | StreamEvent[str] | ProgressEvent | EpochCompletedEvent

adapter = TypeAdapter(TrainingEvent)
schema = adapter.json_schema()
```

`StreamEvent[T]` is the concrete discriminated union of built-in UI
notifications, including compaction and spill. `LogEvent` contains the built-in
recorded events. The open return type `StreamItem[T]` includes application
extension bases; class patterns preserve the structured `RunResultEvent[T]`
result type. An explicit application union gives the type checker knowledge of
its custom variants.

Loading a plugin dynamically cannot alter an existing static union. Consumers
can ignore unmatched event classes. Applications that use exhaustive matching or
a closed JSON union must maintain that explicit list when adopting additional
variants; an optional `case _: pass` does not change their schema.

To store events as JSON, build a `TypeAdapter` over the union of the classes you
keep, as above, and write their JSON with your own rows. Harnessed does not read
stored events back. A live session exposes its complete catalog at
`session.log.registry`.

Use `context={"events": session.log.registry}` when validating a JSON terminal
result whose events include application events; without it, only built-in events
are read. Request IDs and approval payloads are data; answer them through
`session.approvals.allow(request_id)` or `session.approvals.deny(request_id)`,
not through an event handle.

`RecordedEvent` and `TransientEvent` describe the role of both built-in and
application classes. Recorded events can appear in current-turn buffers,
returned results and the UI stream. A store receives them in `commit.events`.
Transient events are live notifications only.
`SessionEvent` is their common root for generic observers; authors subclass one
of the two concrete roles.

Import the rules plugin's `RuleTriggeredEvent` and its `RuleAction` values from
`harnessed.plugins.rules`.

Run `uv run python -m examples.plugin_authoring.12_custom_events` to stream events,
generate a schema and round-trip a recorded event through JSON.


## Events on a configured plugin recipe

A configured plugin declares `emits = FILE_EVENTS` just like a plain plugin.
Event types remain module-level contracts. `@hook(DocumentReadEvent)` subscribes
to the type without adding a dependency on a producer; the observer may start
without one and receive events from multiple producers. Producers declare event
classes, while hooks belong to individual activations. Disposal removes listeners.

Run `uv run python -m examples.plugin_authoring.13_plugin_recipes` for one complete example of
`Plugin[DocumentToolsConfig]`, explicit `config=DocumentToolsConfig(...)`, `FILE_EVENTS`,
`ToolContext.emit(...)`, an independent observer and a composition factory.
