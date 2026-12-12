# Typed events and extensions

Import the domains you observe from `harnessed.events`. Each member is a
class usable in patterns, annotations, `isinstance` and hooks. The terminal
`TurnResultEvent` and typed stream unions live in `harnessed.events.stream`.

```python
from harnessed.events import Compaction, Model, Reasoning, Text, Tool

async with session.stream("Inspect the project.") as run:
    async for event in run:
        match event:
            case Text.DeltaEvent(text=text):
                print(text, end="", flush=True)
            case Reasoning.DeltaEvent(text=text):
                ui.show_reasoning(text)
            case Compaction.StartedEvent():
                ui.show_compacting()
            case Compaction.AppliedEvent() as applied:
                ui.show_tokens_saved(applied.freed_tokens)
            case Compaction.FinishedEvent():
                ui.hide_compacting()
            case Model.RetryScheduledEvent() as retry:
                ui.show_retry(retry.reason, retry.delay_seconds)
            case Model.AttemptStartedEvent():
                ui.hide_retry()
            case Tool.ExecutionStartedEvent(call_id=call_id):
                ui.show_tool(call_id)
```

The provider may omit the delay. Clear pending UI indicators when leaving the
stream, including cancellation during backoff. If a module also configures
history reduction, use `import harnessed` and `harnessed.Compaction(...)`
for the configuration, leaving `Compaction` free for the event namespace.

Tags are stable namespaced strings, including `text.delta`, `reasoning.delta`,
`tool.call.requested`, `approval.needed`, `compaction.applied` and `spill.created`.
They do not depend on the Python class name. `EventKind`, closed states and
outcomes such as `TurnOutcome` are also exported directly from `harnessed.events`.
The [event reference](../reference/events.md) lists every built-in event and its
delivery surface. Start with the [minimal stream consumer](streaming.md) and add
cases for the capabilities your application displays. Matching every event is
not required.

## Migrate flat event imports

Starting with 0.37.0, `harnessed.events` groups built-in event classes by domain.
Import the domain once and use its member wherever you previously used the
class, including constructors, hooks, annotations and class patterns.

| Previous import from `harnessed.events` | Import now | Use in Python |
| --- | --- | --- |
| `TextDeltaEvent` | `Text` | `Text.DeltaEvent` |
| `ReasoningDeltaEvent` | `Reasoning` | `Reasoning.DeltaEvent` |
| `CompactionAppliedEvent` | `Compaction` | `Compaction.AppliedEvent` |
| `ModelRetryScheduledEvent` | `Model` | `Model.RetryScheduledEvent` |
| `ToolExecutionStartedEvent` | `Tool` | `Tool.ExecutionStartedEvent` |
| `SystemMessageEvent` | `Message` | `Message.SystemEvent` |
| `UserMessageEvent` | `Message` | `Message.UserEvent` |
| `AssistantMessageEvent` | `Message` | `Message.AssistantEvent` |
| `ObservationsIncludedEvent` | `Observation` | `Observation.IncludedEvent` |

If a module already imports `Plugin` from `harnessed` or `Model` from
`harnessed.models`, qualify one of the imports to keep both meanings clear.
For example, `from harnessed.events import Plugin as PluginEvents` makes
`PluginEvents.ValueChangedEvent` available alongside the plugin base class.

Keep using `TurnResultEvent` from `harnessed.events.stream` and the existing
event tags in serialized data. The namespace change requires no data migration.
Other changes in 0.37.0 introduce new
[session and audit formats](sessions.md#read-compatibility-and-offline-migration).
Existing plugin event declarations continue to work. Use
[generated types](#generate-types-for-editors-and-distributions) to expose
members of `emits` automatically to downstream type checkers.

## Correlate event lifecycles

The log and UI stream consume the same event vocabulary. A `DurableEvent` is
recorded in the log and may also be projected onto the stream. A `TransientEvent`
is live only. Use the reference's *Durable* and *On stream* columns to choose
notifications.

For application tools, distinguish pending calls, human approval, and execution:

```python
from harnessed.events import Approval, Tool

async with session.stream("Publish the report") as run:
    async for event in run:
        match event:
            case Tool.CallRequestedEvent(call=call):
                ui.tool_pending(call.id, call.name)
            case Approval.NeededEvent(call=call, reason=reason):
                ui.tool_awaiting_approval(call.id, reason)
            case Tool.ExecutionStartedEvent(call_id=call_id):
                ui.tool_running(call_id)
            case Tool.ProgressEvent(call_id=call_id, text=text):
                ui.tool_progress(call_id, text)
            case Tool.CallFinishedEvent(call=call, result=result):
                ui.tool_done(call.id, result)
```

The approval UI answers through `session.approvals`; execution starts only after
permission. Denied calls finish without an execution-start notification.

| Activity | Identity | Completion |
| --- | --- | --- |
| Turn | `turn_id` | `Turn.EndedEvent` in the execution stream; `TurnResultEvent.result.turn_id` on normal UI stream exhaustion |
| Model request | `request_id` | `Message.AssistantEvent` or `Model.RequestFailedEvent` |
| Observed provider attempt | `(retry_kind, retry_group_id, attempt)` with `retry_kind=PROVIDER` | `Model.AttemptFinishedEvent`; unknown provider counts remain `None` |
| Runtime recovery or correction | `(retry_kind, retry_group_id)` | Attempt notifications correlate distinct model `request_id` values within that group |
| Generated message | `message_id`, then `Message.AssistantEvent.message.id` | The accepted or interrupted assistant message, when admitted |
| Tool argument preview | `(message_id, call.index)` / `(message_id, delta.index)` | No paired terminal preview event; the completed assistant message is authoritative |
| Scheduled tool call and its execution | `call.id` / `call_id` | `Tool.CallFinishedEvent` for the call; `Tool.ExecutionFinishedEvent` for execution |
| Approval question | Approval `request_id` | `Approval.ResolvedEvent`; answer through `session.approvals` |
| Applied compaction | `Compaction.AppliedEvent.id` | The event itself commits the history projection |
| Compaction attempt | `compaction_id` | `Compaction.FinishedEvent`, including discarded, failed and cancelled attempts |

Model request IDs and approval request IDs identify separate activities despite
sharing the field name `request_id`. Preview indexes are local to one generated
message and must not be used alone as session-wide tool identities.

Durable completion records describe runtime state. A UI consumer may disconnect,
overflow or fail before receiving them, and a failed stream need not emit
`TurnResultEvent`. Applications own their local activity state and cleanup;
see [completion and delivery](streaming.md#completion-and-delivery).

## Observe events in plugins

The same classes work with kernel hooks and session subscriptions:

```python
from harnessed import Plugin, hook
from harnessed.events import Compaction, Model


class Telemetry(Plugin):
    @hook(Compaction.AppliedEvent)
    def compacted(self, event: Compaction.AppliedEvent) -> None:
        print(event.freed_tokens)

    @hook(Model.RetryScheduledEvent)
    def retry(self, event: Model.RetryScheduledEvent) -> None:
        print(event.reason, event.delay_seconds)
```

`Turn.EndedEvent` is the durable record closing a turn, with its ID and outcome.
`TurnResultEvent[T]` is the terminal UI stream notification carrying the
assembled `RunResult[T]`. Likewise, `Tool.ExecutionFinishedEvent` records execution
before result review, while `Tool.CallFinishedEvent` commits the final result to
history and the UI stream. These remain separate events.

## Model request lifecycle

`Model.RequestedEvent(request, model=info, request_id=...)` records the final submitted
snapshot after request hooks, output configuration and compaction, alongside
the selected `ModelInfo`. Effective generation settings are part of the request;
the selected model is event metadata, not a request override. It marks a
Harnessed model invocation, rather than an individual HTTP transport attempt.
Harnessed assigns a fresh UUID to every invocation, including retries after a
context limit. `Message.AssistantEvent` and response
`Model.UsageRecordedEvent` carry that same `request_id`. Compaction usage has
`purpose=UsagePurpose.COMPACTION` and no response request ID. Each usage event
names the `ModelInfo` that served the request in `model`, which is `None` for
events recorded before 0.35.0 and for summarizers that report no model.

Every request closes exactly once with an assistant message, including an
`interrupted=True` partial response, or `Model.RequestFailedEvent`. Its
`ModelRequestOutcome` is `FAILED`, `CANCELLED` or `CONTEXT_EXCEEDED`. A request
observer that fails after the start was committed also produces a failure.
Completion writes drain cancellation before runtime cleanup proceeds.

A partial assistant message is already the request's completion; there is no
additional `Model.RequestFailedEvent` for that same request. Conversely, a failure
record does not imply that the whole turn cannot continue. A context-limit retry
can start a new step and a new request after compaction. Inspect the turn result
separately to determine its final outcome.

Transport retries inside the provider SDK remain inside one Harnessed request.
Observed attempts have transient diagnostics; they do not create additional
durable `Model.RequestedEvent` snapshots. Runtime context recovery and output
correction create new requests whose durable retry metadata links them to the
preceding request. See [model and retry activity](streaming.md#model-and-retry-activity)
for counters, separate retry kinds and missing provider telemetry.

Plugins can inject `SessionLog` from `harnessed` and call `log.request(id)` to
retrieve the submitted snapshot, or `log.request_finished(id)` to inspect its
completion. Version 3 records require explicit request IDs and reject older
formats without migration. Recovery closes orphan requests as
cancelled before repairing their turn.

`Observation.IncludedEvent(request_id, observations)` records the observation
messages actually present after request transformation. It follows the request
event even when the tuple is empty. Each `IncludedObservation` carries its source,
refs, originating turn and step, and message ID. The receipt covers the complete
text/image snapshot; see [observation delivery](context.md).

Compaction start/finish and model attempt/retry notifications are also public
typed events. Their activity records are transient; successful compaction remains
a durable `Compaction.AppliedEvent`. See [compaction activity](compaction.md#display-compaction-activity)
and [model retry activity](streaming.md#model-and-retry-activity) for correlation,
outcomes, unknown provider counters and cancellation semantics.

## Tool lifecycle

For an application asking whether a tool is finished, observe
`Tool.CallFinishedEvent`. It includes the complete `call` and final `result`, also
when policy denied the call or recovery supplied an interruption error.

| Event | Meaning | Durable log | UI stream |
| --- | --- | --- | --- |
| `Tool.CallGenerationStartedEvent` | The model began generating a call preview; no scheduling or execution yet | No | Yes |
| `Tool.CallRequestedEvent` | A complete call was accepted for scheduling, before policy checks | Yes | Yes |
| `Tool.ExecutionStartedEvent` | Execution is about to be invoked, after policy permits it | Yes | No |
| `Tool.ExecutionFinishedEvent` | Raw execution output is safely recorded, before result review | Yes | No |
| `Tool.CallFinishedEvent` | The final reviewed and limited result is committed in model order | Yes | Yes |

`Tool.ArgumentsDeltaEvent` updates the generation preview and `Tool.ProgressEvent`
reports progress. Neither is a completion signal. UI request and completion
events are the same immutable objects recorded in the durable log. Structured
output control calls remain hidden from the application tool UI.

Successful calls proceed from request through execution to completion. Denied
calls skip execution. Recovery never publishes an unreviewed execution receipt as
a final result or repeats a tool to recover its output.

Each execution start has exactly one `Tool.ExecutionFinishedEvent`, including
timeouts and cancellation. Its result uses `ToolStatus.TIMEOUT` or
`ToolStatus.CANCELLED` for those outcomes. Recovery writes a cancelled receipt
for an unfinished execution, including an execution whose call was never saved.
`log.execution_pending(call_id)` reports a start awaiting its receipt.

## Compaction records

`Compaction.AppliedEvent` is a durable commit, also forwarded to the UI stream.
Its `id` identifies the applied compaction, `through` selects the history prefix,
and `before_tokens` / `after_tokens` describe the estimated request size change.
It is emitted only after a useful summary has been validated and committed.
Skipped, failed and non-reducing attempts do not produce this event. Summary
usage can still be recorded with `UsagePurpose.COMPACTION`.

`Compaction.StartedEvent` and `Compaction.FinishedEvent` describe the live attempt
and share `compaction_id`. On success, `Compaction.AppliedEvent.id` equals that
identity and the applied record precedes the finish. A failed or discarded
attempt can finish without an applied record. Start and finish are transient;
the applied record is durable. See
[compaction activity](compaction.md#display-compaction-activity) for outcomes.

## Declare application events

List event classes once in the plugin's `emits` tuple. Consumers can match
them through the plugin alongside built-in events in the ordinary stream.

```python
from harnessed.events import Text
from training.plugin import Training

async with session.stream("Train the model") as run:
    async for event in run:
        match event:
            case Training.EpochCompletedEvent(epoch=epoch):
                print("Completed epoch", epoch)
            case Training.ProgressEvent(percent=percent):
                print("Training", percent)
            case Text.DeltaEvent(text=text):
                print(text, end="")
```

In `training/events.py`, define ordinary module-level classes. `@event`
creates a frozen dataclass with a validated `Literal` discriminator and its
matching default. Give each tag a stable, dot-separated `StrEnum` value.
`TransientEvent` carries a live notification. `DurableEvent` also enters the
session log.

```python
from enum import StrEnum

from harnessed import event
from harnessed.events import DurableEvent, TransientEvent


class TrainingEventKind(StrEnum):
    PROGRESS = "training.progress"
    EPOCH_COMPLETED = "training.epoch.completed"


@event(TrainingEventKind.PROGRESS)
class ProgressEvent(TransientEvent):
    percent: float


@event(TrainingEventKind.EPOCH_COMPLETED)
class EpochCompletedEvent(DurableEvent):
    epoch: int
```

In `training/plugin.py`, import the classes and emit their instances.

```python
from harnessed import Inject, Plugin, ToolContext, tool

from .events import EpochCompletedEvent, ProgressEvent


class Training(Plugin):
    emits = (ProgressEvent, EpochCompletedEvent)

    @tool(readonly=True)
    async def train(self, *, ctx: Inject[ToolContext]) -> str:
        """Simulate one epoch of training."""
        await ctx.emit(ProgressEvent(percent=50.0))
        await ctx.emit(EpochCompletedEvent(epoch=1))
        return "Done"
```

`Training.ProgressEvent is ProgressEvent` as soon as Python creates the plugin
class. This also makes `@hook(Training.ProgressEvent)` available before mounting.
Subclasses inherit their parents' event classes and can declare additional
ones. A repeated event name or a collision with a plugin member raises
`TypeError` at class creation. Existing `events = (...,)` declarations still
register codecs. Use one declaration style per plugin.

The class pattern identifies an event type. If evaluation also reports
progress, give `Evaluation.ProgressEvent` its own class and tag, such as
`evaluation.progress`. If two plugins share the same class, both patterns
match it. Include a source identifier in the payload when callers need to
distinguish individual producers of the same type.

`await ctx.emit(event)` and `await session.emit(event)` admit execution records
or publish transient notifications through the event catalog. Custom events also
reach that turn's UI stream. Serializable records appear in current-turn buffers
and returned results; transient notifications are live only. Neither surface
creates an archive. Applications subscribe or use hooks to save a complete audit.
Custom audit records are excluded from conversation snapshots.

The Agent collects declarations before runtime startup. `session.mount(plugin)`
registers types before setup and retains their codecs after disposal. Catalogs
are isolated between sessions. An external audit reader must supply its own
matching declarations for custom records. Importing a conversation snapshot does
not require plugin declarations used only by an earlier audit.

Different classes cannot share a tag. Mutable dataclasses, missing Literal tags,
non-finite or mutable payloads, and subclasses of built-in event kinds are
rejected. Use scalar values, tuples and immutable nested dataclasses for payloads.
Custom records are application data; they do not change the core turn/control
state machine or become model messages automatically.

### Generate types for editors and distributions

The tuple is the single declaration for registration, hooks and matching.
Consumers of a typed wheel can use `Training.ProgressEvent` in annotations
and get completion for `percent` immediately. To prepare that wheel with
setuptools, add Harnessed to the plugin's build requirements and select
its build command in the plugin's `pyproject.toml`. Keep Harnessed in the
plugin's runtime dependencies too.

```toml
[build-system]
requires = ["setuptools>=77.0.3", "harnessed>=0.37.0"]
build-backend = "setuptools.build_meta"

[tool.setuptools.cmdclass]
build_py = "harnessed.stubs.build.BuildPy"
```

The command generates sibling `.pyi` files and a `py.typed` package marker
in the wheel build directory. Editable installs generate stubs beside the
sources. During development, run the watcher on the plugin package to pick
up changes while editing. For other build backends, run the generator once
and include the stubs and a `py.typed` marker as package data.

```sh
python -m harnessed.stubs training
python -m harnessed.stubs training --watch
python -m harnessed.stubs training --check
```

Generation reads Python syntax without importing the plugin. Use a direct
`Plugin` base, plain event class references and a tuple literal or a tuple
constant in the same module. The member name is the class name, so define
`ProgressEvent` for `Training.ProgressEvent`. Name the plugin's other public
attributes explicitly in the class body and annotate its methods. The stub
describes the complete module, including these signatures. Hand-written
stubs are protected. The read-only `--check` reports stale generated files
for projects that check them in. See the [training package](https://github.com/mathisarends/harnessed/tree/main/examples/plugin_authoring/training).

## Discriminated unions and JSON

Pydantic supplies validation and schemas without requiring BaseModel events:

```python
from pydantic import TypeAdapter
from harnessed.events import LogEvent
from harnessed.events.stream import StreamEvent

type TrainingEvent = (
    LogEvent | StreamEvent[str] | Training.ProgressEvent | Training.EpochCompletedEvent
)

adapter = TypeAdapter(TrainingEvent)
schema = adapter.json_schema()
```

`StreamEvent[T]` is the concrete discriminated union of built-in UI notifications,
including compaction and spill. `LogEvent` contains the built-in durable audit
events. The open return type `StreamItem[T]` includes application extension
bases; class patterns preserve the structured `TurnResultEvent[T]` result type.
An explicit application union gives the type checker knowledge of its custom
variants. Loading a plugin dynamically cannot alter an existing static union.
Consumers can ignore unmatched event classes. Applications that use exhaustive
matching or a closed JSON union must maintain that explicit list when adopting
additional variants; an optional `case _: pass` does not change their schema.

For durable JSON envelopes, import `EventRegistry` from `harnessed.events.registry`.
`EventRegistry(Training.emits)` provides `schema()`,
`encode(event)` and `decode(record)`. A live session exposes its complete catalog
at `session.log.registry`. Use `context={"events": registry}` when decoding a
Pydantic terminal result whose nested log contains application events.
`builtin_codec()` from `harnessed.events.codec` encodes and decodes built-in
events only; it is the default when no registry is supplied.
Request IDs and approval payloads are data; answer them through
`session.approvals.allow(request_id)` or `session.approvals.deny(request_id)`, not through an event handle.

`DurableEvent` and `TransientEvent` describe persistence for both built-in and
application classes. `SessionEvent` is their common root for generic observers;
authors subclass one of the two concrete roles. Durable events may also appear
on the UI stream; transient events never enter the audit codec.

The rules plugin exposes `Rules.RuleTriggeredEvent`. The same class and its
`RuleAction` values are available from `harnessed.plugins.rules`.
Decoding `rule.triggered` requires the plugin's declaration in the registry.
A missing declaration raises an unknown-event error.

Run `uv run python -m examples.plugin_authoring.12_custom_events` for streaming, schema generation
and replay in one offline example.


## Events on a configured plugin recipe

A configured plugin declares `emits = FILE_EVENTS` just like a plain plugin.
Event types remain module-level contracts. `@hook(DocumentReadEvent)` subscribes
to the type without adding a dependency on a producer; the observer may start
without one and receive events from multiple producers. Producers declare codecs,
while hooks belong to individual activations. Disposal removes listeners and
retains registered codecs for later audit decoding.

Run `uv run python -m examples.plugin_authoring.13_plugin_recipes` for one complete example of
`Plugin[FileToolsConfig]`, explicit `config=FileToolsConfig(...)`, `FILE_EVENTS`,
`ToolContext.emit(...)`, an independent observer and a composition factory.
