# Compact long conversations

Compaction replaces older working history with a handoff and retains the last
complete model/tool steps unchanged. Exported `SessionState` values
contain this compacted conversation. Store a complete audit externally when
historical records are needed.

```python
from harnessed import Agent, Compaction, Context
from harnessed.context import at_ratio

agent = Agent(
    model=model,
    context=Context(
        max_tool_output_chars=16_000,
        compaction=Compaction(trigger=at_ratio(0.8, fallback_tokens=64_000), keep_last_steps=2),
    ),
)
```

After compaction the model sees, in this order:

1. the system prompt,
2. the user's recent messages and the input of the active task, word for word,
3. the handoff,
4. the last `keep_last_steps` steps.

## Who writes the handoff

By default the session's model does, as the next message of its own conversation. The
system prompt, tools and history stay the same, so the provider reads them from its
[prompt cache](prompt-caching.md). If the model answers with a tool call, it is asked
once more without tools. A conversation that no longer fits the window is sent as text.

`Compaction(native=True)` uses the compaction that the provider trained its model for:

```python
context = Context(compaction=Compaction(native=True))
```

| Model | Result |
| --- | --- |
| OpenAI Responses on OpenAI and Azure | An encrypted item that only this model can read |
| Claude models with on-demand compaction | A signed, readable summary |
| Any other model | The handoff described above |

Triggers and events stay the same. Targets, `max_summary_tokens`, `prompt` and
[handover notes](#add-a-plugin-handover-note) apply to written handoffs only. The
provider reads the result in place of everything before it, including the kept user
messages. A different model that continues after an encrypted item sees those messages,
the retained steps and a note that the rest is unreadable.

[`model=` and `summarizer=`](#prompts-and-summarization-models) hand the work to another
model or your own code.

## Let the model choose the moment

A threshold can interrupt a task halfway. `Compaction(tool=True)` offers the model the
tool `compact_context` for when a piece of work is finished. Compaction then runs before
the next step of the same turn. The trigger stays active.

## Server-side compaction with OpenAI Responses

`ServerSideCompaction` lets the provider compact during normal generation. Choose a
threshold that leaves room for new input, tool results and output.

```python
from harnessed import Agent, Context, ServerSideCompaction

agent = Agent(
    model="openai-responses:gpt-6.1-terra",
    context=Context(compaction=ServerSideCompaction(threshold_tokens=100_000)),
)
```

Without a fallback, opening the session raises `ConfigError` if the adapter
lacks server-side compaction, as OpenAI Chat Completions does. The check uses the
local model profile, so a gateway can still reject the first request. It is repeated
for the selected model on each step.

### Allow local summaries

Pass an explicit fallback to allow models without server support. The fallback's
trigger applies when the active model lacks the capability.

```python
from harnessed import Compaction, Context, ServerSideCompaction

context = Context(
    compaction=ServerSideCompaction(
        threshold_tokens=100_000,
        fallback=Compaction(keep_last_steps=2),
    ),
)
```

With a fallback, a request over the local budget, recovery from a context
overflow and `session.compact()` use local summaries. Without one, the usual
budget and provider errors propagate and `session.compact()` returns `None`.
Other provider errors always propagate, including rejection of the option by
a gateway.

### Replay and persistence

The adapter sends
[`context_management`](https://developers.openai.com/api/docs/guides/compaction#server-side-compaction)
on each Responses request. OpenAI decides when to compact. Its encrypted
item travels in the assistant's provider state, including through a session
restart. With stateless replay the next request keeps the opening system
instructions, the response carrying the latest item and subsequent messages.
Local token estimates cannot measure the encrypted content.

Server compaction leaves the local transcript intact and emits no compaction events.
Retention, prompts, targets and handover hooks apply to local summaries.
Choose either `ServerSideCompaction` or the raw `openai_context_management` option.

## Triggers and retention

The default trigger, `at_ratio(0.8)` from `harnessed.context`, measures estimated
input plus reserved output as a fraction of the effective window.
`Context(max_tokens=...)` caps that window. `at_ratio(at, fallback_tokens=...)`
adds an absolute trigger for models with unknown windows. `trigger=` also takes
a custom synchronous function of `ContextState`. For turn-based compaction use
`every_turns(n)` from `harnessed.context`. A plugin may handle `DeferCompaction`
from `harnessed.hooks` and return `True` to defer one eligible automatic
attempt. The next eligible attempt proceeds. Forced and manual compaction
bypass this checkpoint.

`keep_last_steps` is a positive integer, defaulting to two. A step is one model
invocation with all its tool calls and results; text-only responses also count.
Retention spans turn boundaries. With seven complete steps and `keep_last_steps=3`, steps
1–4 become a summary and steps 5–7 remain verbatim. An initial history seeded
with [`SessionState.from_messages()`](sessions.md#start-from-a-message-history)
can be summarized even before the first recorded step.

Earlier messages with `InputOrigin.USER` stay as well, newest first, up to
`keep_user_tokens` (20,000) and at most a tenth of the conversation or target. A message
that does not fit is left to the handoff. `keep_user_tokens=0` summarizes all of them.

The active task's inputs, steering and context remain protected, along with
inputs needed to interpret retained steps from earlier turns. An unfinished
step and current observations remain protected in addition to the completed
suffix. Original message identities, tool-call IDs, multimodal content and
provider state are preserved, in order, once each. Completed tools never rerun.
Old summaries become input to the next summary rather than accumulating.

Changing retention cannot recover discarded history. Completed-step boundaries
survive snapshots and restarts.

## Prompts and summarization models

`prompt` replaces the request for the handoff. Omission selects the
public `DEFAULT_COMPACTION_PROMPT`. A string or sync/async factory may be used;
empty prompts and empty factory results are rejected. A factory is evaluated
once per summarization attempt and receives an immutable `CompactionContext`:

- `history_to_compact`: messages replaced by the summary, including a previous summary.
- `retained_context`: non-instruction messages that remain verbatim.
- `instructions`: effective agent system instructions from the captured request.
- `state`: captured request sizes, output reserve, window and turn count.
- `target_tokens`: resolved explicit whole-input target, or `None`.

Use `model=some_model` or `model="provider:model"` to select a separate
summarization model. Wrap native PydanticAI models in `PydanticAIModel` explicitly. Owned
model resources close with the plugin. This model receives the history as text in
labeled sections, with `prompt` as its system prompt and without tools. Images are
replaced by an omission marker.

If imported history or a conversation sent as text exceeds the known window, it is
processed in chronological blocks that carry a handoff from one to the next. A block the
provider rejects for its length is retried with less text. The history changes only
after the final handoff fits the session's input budget.

Custom summarizers receive the original typed content, including image references:

```python
from harnessed.context import CompactionRequest, Summary


class MySummarizer:
    async def summarize(self, request: CompactionRequest) -> Summary:
        # Read request.context and honor request.max_summary_tokens.
        return Summary("A complete continuation handoff.")
```

Pass an implementation with `summarizer=MySummarizer()`. This is mutually
exclusive with explicit `model` and `prompt`. `Summary(text, usage=...)` reports
incurred `ModelUsage`, including for rejected candidates. Add `model=ModelInfo(...)`
to attribute that usage to a model and let the `Pricing` plugin price it;
`SummaryError` accepts the same `model` argument.

## Budgets and targets

The SDK derives a summary budget from available request space, model output
limits and the optional `max_summary_tokens`. If it cannot derive a finite
bound, set an explicit ceiling to avoid `ConfigError`. Token measurements use
one session counter and calibration snapshot per operation. The default counter estimates
UTF-8 bytes / 4 and calibrates from reported provider usage. Supply a tokenizer
through `Service(TokenCounter, counter)` when available. `Agent` lists the
default counter as `TokenEstimates()`.

`target_ratio` or `target_tokens` optionally sets an upper bound for the **entire
input request after compaction**, including fixed instructions and tool/output
schemas. They are mutually exclusive. Ratios require a known effective window
and exclude the output reserve; the hard input ceiling remains `window - reserve`.

`max_summary_tokens` is an optional positive ceiling for summary text measured
with the session counter. Generated text is never sliced to fit. Empty output,
repeated tool calls and provider-truncated output cannot be committed. At most one further
summarization call can request a tighter summary or give a truncated response
more generation room. All incurred usage is recorded. The smallest complete,
valid candidate is retained; an explicit text ceiling remains mandatory.

Targets are best effort. Protected content alone may exceed the target; in that
case the runtime skips a futile target retry and attempts useful compaction
within the hard budget. A smaller candidate may be committed with
`target_reached=False`. Protected inputs and steps are never truncated to fit.

Automatic compaction runs after request hooks and before the provider call.
Non-reducing attempts back off for two more closed turns or two more completed
steps in the active turn. Forced and manual attempts bypass backoff. A provider
`ContextLengthExceeded` before a visible partial response may trigger one smaller
projection and a new step, within the normal step limit. This recovery never
re-executes completed tools and remains limited to one per turn.

## Measure context occupancy in a plugin

A plugin that adapts to a filling context depends on `ContextMeter` from
`harnessed.context`. `await meter(request)` returns the same `ContextState` that
compaction triggers receive: estimated input tokens, the reserved output
tokens, the effective window and the turns since the last compaction. The
effective window is the model window capped by `Context(max_tokens=...)`, or
that cap alone when the model does not report a window. `ratio` is `None` only
when both are unknown.

```python
from harnessed import Plugin, hook, needs
from harnessed.context import ContextMeter
from harnessed.hooks import Next, PrepareRequest
from harnessed.models import ModelRequest, UserMessage


class SaveEarly(Plugin):
    meter = needs(ContextMeter)

    @hook(PrepareRequest)
    async def _remind(self, event: PrepareRequest, next_: Next[ModelRequest]) -> ModelRequest:
        request = await next_()
        state = await self.meter(request)
        if state.ratio is not None and state.ratio >= 0.7:
            request = request.append_message(UserMessage("Save your progress notes now."))
        return request
```

Counting tokens can call the provider, so measure only the requests whose
occupancy the plugin needs.

## Add a plugin handover note

`PrepareCompaction` runs once before generating candidates for an eligible
automatic, recovery or manual compaction. A plugin can inspect the effective
agent request and offer text to prepend to the committed summary.

```python
from harnessed import Plugin, hook
from harnessed.hooks import PrepareCompaction
from harnessed.models import ToolRequirement


class TaskMemory(Plugin):
    @hook(PrepareCompaction)
    def _handover(self, event: PrepareCompaction) -> None:
        if event.request.tool_requirement == ToolRequirement.no_tool():
            return
        if any(tool.name == "read_file" for tool in event.request.tools):
            event.add_note(
                key="my-plugin.task-memory",
                text='Read the checkpoint with read_file(path="task.md") before continuing.',
                min_summary_tokens=64,
            )
```

Keys must be unique within a compaction. Notes are considered in hook order
(lower priority values first, then registration order) and in the order each
hook adds them. Harnessed budgets notes separately for each candidate and gives
the remaining text budget to the configured summarizer.

A note can reserve space only if the remaining budget meets every selected
note's `min_summary_tokens` (default `1`). If the combined text or the measured
request exceeds its budget, the runtime evaluates the generated summary by
itself.

Treat `add_note` as a proposal. Use `CompactionAppliedEvent.accepted_note_keys`
to update durable plugin state after commit. The first automatic request that
uses the compacted history includes the accepted notes in its summary. The
same summary text is retained when the session is reopened.

## Display compaction activity

`CompactionStartedEvent`, `CompactionAppliedEvent`, and
`CompactionFinishedEvent` are exported by `harnessed.events`. Start/finish share
`compaction_id`; a committed record uses the same `id`. Finished outcomes are
`APPLIED`, `DISCARDED`, `FAILED` and `CANCELLED`. Errors and cancellation propagate.
An observer failure after commit still reports `APPLIED` and committed sizes.

All three capture `before_tokens`, `context_window`, `reserve_tokens` and
`target_tokens`. Applied records require integer `after_tokens`. A discarded
finish reports the unchanged input count; failure/cancellation has no after
count unless a projection was committed. Derived properties expose
`before_ratio`, `after_ratio`, `freed_tokens` and `target_reached` wherever their
inputs exist. Started events expose only `before_ratio`.

Occupancy ratios are estimates of the input only and remain `None` without a window.
With a 200,000-token window, input counts of 172,000 → 72,000 produce ratios of
0.86 → 0.36 and `freed_tokens=100_000`.

`session.stream()` forwards these events during a turn. Use
`session.subscribe(transient=True)` for session-wide activity, including manual
compaction while idle or paused. Start/finish are not persisted history.

## Compact manually

`await session.compact()` returns the committed record, or `None` when there is
no eligible prefix or smaller valid projection, or when `ServerSideCompaction`
has no local fallback. It works with a plain
`Context()`, which `Agent` always places, using the session model and retaining
the latest two complete steps. With `Context(compaction=...)` it uses that
configuration. Pause a running turn first;
compaction preserves pause state. Incoming queued input can arrive during
summarization, but its model step waits until compaction finishes.

## Replace the context strategy

Pass a [`ContextStrategy`](../reference/sdk.md#context-strategy) to
`Agent(context=...)`, or use `session.mount(strategy)` for a temporary
replacement. A custom strategy takes over request preparation,
overflow recovery and manual compaction. The default tool output limit of
32,000 characters applies unless the composition configures another limit.

Set the class attribute `keeps_history = True` on a strategy whose requests contain
every recorded message that compaction has not removed. Otherwise loaded skills are
[restated](skills.md) and only the system prompt and tools are
[cached](prompt-caching.md).
