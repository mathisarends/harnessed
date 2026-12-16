# Event reference

Import namespaces such as `from harnessed.events import Model, Text` and use
`Model.RetryScheduledEvent` or `Text.DeltaEvent` for hooks and pattern matching.
Built-ins are immutable dataclasses with an
explicit namespaced `type` discriminator. Tags are independent of class names.

`StreamEvent[T]` is the discriminated union of built-in UI notifications below.
`StreamItem[T]` also admits declared application events. `LogEvent` is the
closed union of built-in recorded events. Every built-in or custom event derives
from `RecordedEvent` or `TransientEvent`; `SessionEvent` is their common root. See
[event schemas and extensions](../guides/events.md#discriminated-unions-and-json)
for validation and explicit application unions.

## UI notifications

`session.stream(...)` selects these notifications for its queued turn. Recorded
notifications are the same objects recorded in `session.events`; transient ones
are available only live. A consumer may handle any subset of informational
events. Live approval questions need an answer or a configured approver.

| Event class | Tag | Recorded | On stream | Meaning / identity |
| --- | --- | --- | --- | --- |
| `Text.DeltaEvent` | `text.delta` | No | Yes | Generated text for `message_id` |
| `Reasoning.DeltaEvent` | `reasoning.delta` | No | Yes | Generated reasoning for `message_id` |
| `Tool.CallGenerationStartedEvent` | `tool.call.generation.started` | No | Yes | Start or reset a preview keyed by `(message_id, call.index)` |
| `Tool.ArgumentsDeltaEvent` | `tool.arguments.delta` | No | Yes | Append or replace preview arguments at `(message_id, delta.index)` |
| `Tool.CallRequestedEvent` | `tool.call.requested` | Yes | Yes | Complete application call accepted for scheduling, identified by `call.id` |
| `Tool.ExecutionStartedEvent` | `tool.execution.started` | Yes | Yes | Invocation of permitted `call_id` is about to begin |
| `Tool.ProgressEvent` | `tool.progress` | Yes | Yes | Progress for a scheduled `call_id` |
| `Tool.CallFinishedEvent` | `tool.call.finished` | Yes | Yes | Final reviewed result for `call.id`, including denial or interruption |
| `Approval.NeededEvent` | `approval.needed` | No | Yes | Live question identified by approval `request_id`; answer through `session.approvals` |
| `Session.StatusChangedEvent` | `session.status.changed` | No | Yes | Session control status observed during this turn |
| `TurnResultEvent[T]` | `turn.result` | No | Yes | Assembled `RunResult[T]`; terminal on normal stream exhaustion |
| `Model.RequestedEvent` | `model.requested` | Yes | Yes | Final request and selected ModelInfo for `request_id`, with runtime retry metadata |
| `Model.RequestFailedEvent` | `model.request.failed` | Yes | Yes | Close `request_id` without an assistant message |
| `Model.AttemptStartedEvent` | `model.attempt.started` | No | Yes | Observed provider or runtime retry attempt starts, scoped by `retry_kind` |
| `Model.RetryScheduledEvent` | `model.retry.scheduled` | No | Yes | Plan a successor to the reported attempt; counters have not advanced |
| `Model.AttemptFinishedEvent` | `model.attempt.finished` | No | Yes | Attempt outcome and `partial` flag; not a turn completion |
| `Compaction.StartedEvent` | `compaction.started` | No | Yes | Summarization attempt starts, identified by `compaction_id` |
| `Compaction.AppliedEvent` | `compaction.applied` | Yes | Yes | Committed history projection, identified by `id` |
| `Compaction.FinishedEvent` | `compaction.finished` | No | Yes | Outcome of `compaction_id`, including discarded, failed and cancelled attempts |
| `Spill.CreatedEvent` | `spill.created` | Yes | Yes | Artifact `ref` created for a tool's `call_id` |
| `Spill.ExpiredEvent` | `spill.expired` | Yes | Yes | Artifact `ref` expired for the given `reason` |
| `Subagent.LinkedEvent` | `subagent.linked` | Yes | Yes | Child origin: parent session, turn and delegation call, with inherited depth limit |
| `Subagent.StartedEvent` | `subagent.started` | Yes | Yes | Parent reference for `child_session_id`, specialist, task, delegation `call_id` and `requested_token_budget` |
| `Subagent.FinishedEvent` | `subagent.finished` | Yes | Yes | Terminal receipt for `child_session_id`, including run ID, answer, optional `stop_reason` and usage for that run and its descendants |
| `Subagent.ApprovalRequestedEvent` | `subagent.approval.requested` | Yes | Yes | Link a forwarded parent call to the child's original approval request |
| `Subagent.UpdatedEvent` | `subagent.updated` | Yes | Yes | Bounded child runtime state and correlated on-demand report |
| `Subagent.MessageSentEvent` | `subagent.message.sent` | Yes | Yes | Parent-acknowledged guidance for a running or queued child |

`Turn.StartedEvent.limits` records the resolved ceilings. When a background
notification wakes an idle coordinator, `prior_tokens` records usage already
charged against the original allowance. It is zero for a fresh turn.

Structured-output control calls do not produce application tool lifecycle
notifications. Generation previews may still include `final_answer`. Transient
notifications can also be observed with `session.subscribe(transient=True)`.
See [streaming](../guides/streaming.md) for focused consumer examples, approval
ownership, delta coalescing and stream cleanup.

## Retry diagnostic fields

`Model.AttemptStartedEvent`, `Model.RetryScheduledEvent` and
`Model.AttemptFinishedEvent` carry these correlation and count fields:

| Field | Contract |
| --- | --- |
| `request_id` | Harnessed model invocation; provider retries retain it, runtime recovery creates a new one |
| `retry_group_id` | Provider: the request ID; runtime: the request starting this recovery or correction group |
| `retry_kind` | `RetryKind.PROVIDER`, `CONTEXT_RECOVERY` or `OUTPUT_CORRECTION`; compare counters only within one kind and group |
| `attempt` | One-based position, or `None` when provider telemetry is unavailable |
| `retry_count` | `attempt - 1` when known; counts retries already started, not planned successors |
| `max_retries` | Maximum retries excluding the initial attempt, or `None` when unknown |

Retry decisions also carry `reason`, optional HTTP `status_code` and optional
`delay_seconds`. Finishes carry `outcome`, `reason`, optional `status_code` and
`partial`. `partial=True` means response parts were emitted; it does not mean
the attempt necessarily failed. `RETRYING` closes an attempt while permitting
a successor. A scheduled successor can be cancelled before starting.

Provider telemetry can be absent, so a finish need not have an observed start.
Runtime recovery first reports a retry start at attempt 2; the preceding
decision describes attempt 1. The recorded `Model.RequestedEvent.attempt` is a
runtime position, not an observed SDK counter. See
[model and retry activity](../guides/streaming.md#model-and-retry-activity)
for provider instrumentation, limits and restoration.

## Audit events

These additional built-ins describe current-turn execution, available through
`session.events`, `session.subscribe()` and kernel hooks. They are not forwarded
as individual notifications by `session.stream(...)`. Events recorded during a
turn are also included in its final `RunResult.events`.

### Turns and inputs

| Event class | Tag | Recorded | On stream | Meaning / identity |
| --- | --- | --- | --- | --- |
| `Inbox.AddedEvent` | `inbox.added` | Yes | No | Queued input `message.id` with its target, context and turn options |
| `Inbox.RemovedEvent` | `inbox.removed` | Yes | No | Input `message_id` removed for the given `reason` |
| `Turn.StartedEvent` | `turn.started` | Yes | No | Turn `turn_id` started from queued `input_id` |
| `Turn.EndedEvent` | `turn.ended` | Yes | No | Outcome of `turn_id` and aggregate `usage` (`ModelUsage`), including compaction |
| `Step.StartedEvent` | `step.started` | Yes | No | Step `(turn_id, step)` started |
| `Step.EndedEvent` | `step.ended` | Yes | No | Outcome of step `(turn_id, step)` |
| `Session.ControlChangedEvent` | `session.control.changed` | Yes | No | Committed control `state` and inbox retention policy |

`Turn.EndedEvent` records the turn outcome. `TurnResultEvent[T]` carries the
assembled result to one UI stream. The latter can be absent when the stream
raises or disconnects; neither event means that the session has no queued work.

### Model requests and context

| Event class | Tag | Recorded | On stream | Meaning / identity |
| --- | --- | --- | --- | --- |
| `Message.AssistantEvent` | `assistant.message` | Yes | No | Accepted or interrupted partial message closing `request_id` |
| `Model.UsageRecordedEvent` | `model.usage.recorded` | Yes | No | Usage and purpose; response usage has a model `request_id` |
| `Model.CacheMetricsEvent` | `model.cache.metrics` | Yes | No | Recorded usage and derived cache hit rate |
| `Observation.IncludedEvent` | `observations.included` | Yes | No | Observation sources and forms present in `request_id` |
| `Message.SystemEvent` | `system.message` | Yes | No | Effective system text at step start, including active runtime mounts |
| `Message.UserEvent` | `user.message` | Yes | No | Accepted user `message` |
| `Message.AppendedEvent` | `message.appended` | Yes | No | Scope `message` with its lifetime and optional `turn_id` |
| `Plugin.ValueChangedEvent` | `plugin.value.changed` | Yes | No | A plugin committed the JSON `value` of its `SessionValue` under `key` |
| `Observation.RecordedEvent` | `observation.recorded` | Yes | No | User `message`, source and refs captured at `(turn_id, step)` |
| `Observation.PolicyAppliedEvent` | `observation.policy.applied` | Yes | No | Explicit observation-count retention policy changed |

A model request closes with exactly one assistant message or request failure.
Usage and included-observation records do not close it. Provider-internal
transport retries share the Harnessed request identity; a context-limit retry
in a new step receives a new identity. See the
[model request lifecycle](../guides/events.md#model-request-lifecycle).

### Tools, approvals and output

| Event class | Tag | Recorded | On stream | Meaning / identity |
| --- | --- | --- | --- | --- |
| `Tool.PolicyAppliedEvent` | `tool.policy.applied` | Yes | No | Policy decision, source and `Denial` reason for `call_id` |
| `Tool.ExecutionFinishedEvent` | `tool.execution.finished` | Yes | No | Raw execution receipt for `call_id`, before result review |
| `Approval.RequestedEvent` | `approval.requested` | Yes | No | Recorded approval question for `request_id`, including call and scope |
| `Approval.ResolvedEvent` | `approval.resolved` | Yes | No | Recorded outcome for approval `request_id`, including the answer's source and optional rationale |
| `Approval.RevokedEvent` | `approval.revoked` | Yes | No | Revoke a reusable grant identified by approval `request_id` |
| `Output.ValidatedEvent` | `output.validated` | Yes | No | Validated output data for `turn_id`, `schema_id` and `message_id` |
| `Output.ValidationFailedEvent` | `output.validation.failed` | Yes | No | Failed output-validation attempt and feedback for `turn_id` |

Execution completion and call completion describe different stages: the raw
receipt precedes review and limits, while `Tool.CallFinishedEvent` commits the
final result. Calls denied before execution still finish without execution
events. See the [tool lifecycle](../guides/events.md#tool-lifecycle).

## Application events and matching

Use `@event` from `harnessed` with a `StrEnum` member on a `RecordedEvent` or
`TransientEvent` subclass. List the classes in `Plugin.emits`. Each class is available by
name on the plugin, for example `Training.ProgressEvent`. A pattern matches
the class regardless of which instance emitted the event. Custom tags must be
unique in the session catalog. Custom events do not drive the built-in control
state machine.

Class patterns can ignore variants the consumer does not display. An explicit
application union or exhaustive match remains the application's chosen closed
set of variants. See [declaring application events](../guides/events.md#declare-application-events)
and [correlation identities](../guides/events.md#correlate-event-lifecycles).

A configured store receives recorded events in `commit.events`. The application
chooses which events to save for an audit. Harnessed restores the conversation
from messages and a checkpoint without reading those events back.


## Compaction measurements

Started, applied and finished events capture `before_tokens`, `context_window`,
`reserve_tokens` and resolved explicit `target_tokens`. Applied events require
integer `after_tokens`; finished events report the committed count for `APPLIED`,
the original count for `DISCARDED`, and `None` on failure/cancellation without a
commit. An observer failure after commit still reports `APPLIED` and its count.

`before_ratio` measures input/window. Applied and finished also expose
`after_ratio`, `freed_tokens` and `target_reached`; unavailable inputs yield `None`.
Ratios exclude output reserve and are not clamped. These whole-request token
estimates are separate from billed summarizer usage.
