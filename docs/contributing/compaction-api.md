# Compaction design

The [compaction guide](../guides/compaction.md) covers configuration and
examples. Changes to compaction must preserve the conversation that the
next model request will see, including tool call and result pairs.

## Ownership

The runtime asks the active `ContextStrategy` to prepare a request, recover
from a context overflow or compact a session manually. The built-in
`Context` strategy owns the compaction machinery.

## Select the history once

Capture the prepared request, token counter calibration and effective window
for the operation. Divide the input into three parts.

| Part | Treatment |
| --- | --- |
| `history_to_compact` | Replace this prefix, including any previous summary, with one complete summary. |
| `retained_context` | Keep protected inputs, recent user messages, observations and the retained suffix in order. |
| `instructions` | Keep the agent's instructions in the agent request. Supply them as reference material to a separate summarizer. |

Count a model response and all its parallel tool calls and results as one
step. Keeping whole steps preserves call IDs, provider state and the context
needed to interpret results. Never split a pair or rerun a completed tool.
A snapshot must preserve the same boundaries after reopening.

The summary stands at the compaction boundary: after the kept messages of the
replaced prefix and before the retained suffix. Earlier user messages placed behind
it would read like new requests.

## Write the handoff

A handoff covers exactly the messages before the boundary. This keeps three
properties:

- The request is a prefix of one the provider has already seen, plus one message, so
  it is read from the prompt cache. Tools, settings and the tool choice must match the
  ordinary request for that. Rule out tools only after the model has called one.
- A provider's compaction item replaces everything in front of it, so it must not
  miss a message that stands there.
- The prefix contains no unanswered tool calls.

A written handoff is a system message. A native one is an assistant message whose
provider state the adapter replays. Its text must make sense to a model that cannot
read that state.

## Decide whether to commit

Measure the entire candidate request, including instructions, tool schemas
and output settings. Three limits answer different questions.

- The input ceiling reserves space for the model's response.
- `max_summary_tokens` limits a written handoff. A truncated summary is
  invalid even if its length fits.
- `target_tokens` or `target_ratio` describes the desired size of the whole
  input. Protected content can make this target unreachable.

A candidate must reduce the input. If the target is unreachable, a useful
reduction can still commit with `target_reached=False`. The context guard
checks the hard limit before sending an ordinary model request. Record usage
even for rejected candidates. Retain the original history on failure.

Plugins can suggest notes through `PrepareCompaction`. Update plugin state
only for keys in `CompactionAppliedEvent.accepted_note_keys`. The committed
summary must survive reopening with the same accepted notes.

## Verify the lifecycle

Correlate the transient start and finish with the recorded `CompactionAppliedEvent`.
A discarded attempt reports unchanged input size. A failure before commit
leaves the conversation untouched. An observer failure after commit must
preserve the applied outcome and measured sizes.

Test automatic, manual and overflow paths with the same retained history.
Include parallel calls, an unfinished step, a paused session, imported
history and cancellation. Compare the next model request with the one
produced after reopening the saved session. See
[compaction events](../guides/compaction.md#display-compaction-activity)
and [session formats](../guides/sessions.md#stored-documents).
