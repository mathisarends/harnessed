# Compact long conversations

Local compaction replaces older working history with a complete summary and retains
the last complete model/tool steps unchanged. Exported `SessionState` values
contain this compacted conversation. Store a complete audit externally when
historical records are needed.

```python
from harnessed import Agent, Compaction, Context

agent = Agent(
    model=model,
    context=Context(
        max_tool_output_chars=16_000,
        compaction=Compaction(at=0.8, fallback_tokens=64_000, keep_last_steps=2),
    ),
)
```

## Server-side compaction with OpenAI Responses

Use `ServerSideCompaction` to ask the provider to compact during normal
generation. Choose a threshold below the effective window with room for new
input, tool results and output.

```python
from harnessed import Agent, Context, ServerSideCompaction

agent = Agent(
    model="openai-responses:gpt-6.1-terra",
    context=Context(compaction=ServerSideCompaction(threshold_tokens=100_000)),
)
```

Without a fallback, opening the session raises `ConfigError` if the adapter
lacks server-side compaction. OpenAI Chat Completions fails this check even
for GPT models. The check uses the adapter and its local model profile. It
does not contact the endpoint, so a gateway can still reject the first request.
The strategy checks the selected model again on each step.

### Configure the Context plugin in a Harness

`Context` fills the context slot. Pass the compaction policy to that plugin.
List a model instance, a token counter and a loop in the same `Harness`.

```python
from harnessed import Context, Harness, ReActLoop, ServerSideCompaction, TokenEstimates
from harnessed.models.pydantic_ai import PydanticAIModel

harness = Harness(
    PydanticAIModel("openai-responses:gpt-6.1-terra"),
    TokenEstimates(),
    Context(compaction=ServerSideCompaction(threshold_tokens=100_000)),
    ReActLoop(),
)
```

### Allow local summaries

Pass an explicit fallback to allow models without server support in either
composition. The fallback's trigger applies when the active model lacks the
capability.

```python
from harnessed import Compaction, Context, ServerSideCompaction

context = Context(
    compaction=ServerSideCompaction(
        threshold_tokens=100_000,
        fallback=Compaction(at=0.8, keep_last_steps=2),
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
PydanticAI handles trimming inside that response and chaining with response
or conversation IDs. Local token estimates cannot measure the encrypted content.

Server compaction leaves the local transcript intact. It does not emit local
summary events or run handover hooks. Retention, prompts and summary targets
apply to local summaries.
Choose either `ServerSideCompaction` or the raw `openai_context_management` option.

## Triggers and retention

`at` measures estimated input plus reserved output as a fraction of the effective
window. `Context(max_tokens=...)` caps that window. `fallback_tokens` is an
absolute trigger for models with unknown windows. `trigger=` takes a custom
synchronous function of `ContextState`. For turn-based compaction use
`every_turns(n)` from `harnessed.context`. A plugin may handle `DeferCompaction`
from `harnessed.hooks` and return `True` to defer one eligible automatic
attempt. The next eligible attempt proceeds. Forced and manual compaction
bypass this checkpoint.

`keep_last_steps` is a positive integer, defaulting to two. A step is one model
invocation and its associated tool calls and results. Parallel tool calls count
as one step; text-only responses also count. Retention spans turn boundaries,
including while idle. With seven complete steps and `keep_last_steps=3`, steps
1–4 become a summary and steps 5–7 remain verbatim. An initial history seeded
with [`SessionState.from_messages()`](sessions.md#start-from-a-message-history)
can be summarized even before the first recorded step.

The active task's inputs, steering and context remain protected, along with
inputs needed to interpret retained steps from earlier turns. An unfinished
step and current observations remain protected in addition to the completed
suffix. Original message identities, tool-call IDs, multimodal content and
provider state are preserved, in order, once each. Completed tools never rerun.
Old summaries become input to the next summary rather than accumulating.

Changing retention cannot recover discarded history. Snapshots retain their
own messages and resource bytes. Completed-step boundaries survive snapshots
and restarts independently of execution-event buffers.

## Prompts and summarization models

`prompt` replaces the summarizer's entire system prompt. Omission selects the
public `DEFAULT_COMPACTION_PROMPT`. A string or sync/async factory may be used;
empty prompts and empty factory results are rejected. A factory is evaluated
once per summarization attempt and receives an immutable `CompactionContext`:

- `history_to_compact`: messages replaced by the summary, including a previous summary.
- `retained_context`: non-instruction messages that remain verbatim.
- `instructions`: effective agent system instructions from the captured request.
- `state`: captured request sizes, output reserve, window and turn count.
- `target_tokens`: resolved explicit whole-input target, or `None`.

The built-in summarizer labels these as separate reference sections. Agent
instructions and historical content remain reference data; only `prompt`
occupies the summarizer's system role. Tools are disabled. Text and captions
are included; images receive an omission marker and are not reanalyzed. Custom
summarizers receive original typed content, including image references.

Use `llm=some_model` or `llm="provider:model"` to select a separate summarization
model. Omission uses the current session model captured for the request. Wrap
native PydanticAI models in `PydanticAIModel` explicitly. Owned model resources
close with the plugin. The built-in path budgets its complete reference request
against the selected model's window and output limits before transport. If a
request with imported history exceeds the summarizer's known window, it
processes the history text in chronological blocks and carries a handoff from
one block to the next. If the provider rejects a block for its length, the
summarizer retries with a smaller block. The history changes only after the final handoff fits
the session's input budget. The operation fails if the retained reference
material leaves too little room for a block or if a summary call fails.

Custom implementations use the public service contracts:

```python
from harnessed.context.compaction import CompactionRequest, Summary


class MySummarizer:
    async def summarize(self, request: CompactionRequest) -> Summary:
        # Read request.context and honor request.max_summary_tokens.
        return Summary("A complete continuation handoff.")
```

Pass an implementation with `summarizer=MySummarizer()`. This is mutually
exclusive with explicit `llm` and `prompt`. `Summary(text, usage=...)` reports
incurred `ModelUsage`, including for rejected candidates. Add `model=ModelInfo(...)`
to attribute that usage to a model and let the `Pricing` plugin price it;
`SummaryError` accepts the same `model` argument. A plain string is not
a valid result. `Summarizer` is exported by `harnessed.context.compaction`.

## Budgets and targets

The SDK derives a summary budget from available request space, model output
limits and the optional `max_summary_tokens`. If it cannot derive a finite
bound, set an explicit ceiling to avoid `ConfigError`. Token measurements use
one session counter and calibration snapshot per operation. The default counter estimates
UTF-8 bytes / 4 and calibrates from reported provider usage. Supply a tokenizer
through `Service(TokenCounter, counter)` when available. `Agent` lists the
default counter as `TokenEstimates()`; a `Harness` that lists `Context` lists a
counter too.

`target_ratio` or `target_tokens` optionally sets an upper bound for the **entire
input request after compaction**, including fixed instructions and tool/output
schemas. They are mutually exclusive. Ratios require a known effective window
and exclude the output reserve; the hard input ceiling separately remains
`window - reserve`. A target of 0.4 is an application choice, not a default.

`max_summary_tokens` is an optional positive ceiling for summary text measured
with the session counter. Generated text is never sliced to fit. Empty output,
tool calls and provider-truncated output cannot be committed. At most one further
summarization call can request a tighter summary or give a truncated response
more generation room. All incurred usage is recorded. The smallest complete,
valid candidate is retained; an explicit text ceiling remains mandatory.

Targets are best effort. Protected content alone may exceed the target; in that
case the runtime skips a futile target retry and attempts useful compaction
within the hard budget. A smaller candidate may be committed with
`target_reached=False`. The normal context guard still blocks an over-budget
ordinary provider call. Protected inputs and steps are never truncated to fit.

Automatic compaction runs after request hooks and before the provider call.
Non-reducing attempts back off for two more closed turns or two more completed
steps in the active turn. Forced and manual attempts bypass backoff. A provider
`ContextLengthExceeded` before a visible partial response may trigger one smaller
projection and a new step, within the normal step limit. This recovery never
re-executes completed tools and remains limited to one per turn.

## Measure context occupancy in a plugin

A plugin that adapts to a filling context depends on `ContextMeter` from
`harnessed.context`. `measure(request)` returns the same `ContextState` that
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
        state = await self.meter.measure(request)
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
the remaining text budget to the configured summarizer. A note can reserve
space only if the remaining budget meets every selected note's
`min_summary_tokens` (default `1`). If the combined text or the measured request
exceeds its budget, the runtime evaluates the generated summary by itself.

Treat `add_note` as a proposal. Use `Compaction.AppliedEvent.accepted_note_keys`
to update durable plugin state after commit. The first automatic request that
uses the compacted history includes the accepted notes in its summary. The
same summary text is retained when the session is reopened.

## Display compaction activity

`Compaction.StartedEvent`, durable `Compaction.AppliedEvent`, and
`Compaction.FinishedEvent` are exported by `harnessed.events`. Start/finish share
`compaction_id`; a committed record uses the same `id`. Finished outcomes are
`APPLIED`, `DISCARDED`, `FAILED` and `CANCELLED`. Errors and cancellation propagate.
An observer failure after commit still reports `APPLIED` and committed sizes.

All three capture `before_tokens`, `context_window`, `reserve_tokens` and
`target_tokens`. Applied records require integer `after_tokens`. A discarded
finish reports the unchanged input count; failure/cancellation has no after
count unless a projection was committed. Derived properties expose
`before_ratio`, `after_ratio`, `freed_tokens` and `target_reached` wherever their
inputs exist. Started events expose only `before_ratio`.

Occupancy ratios describe input only, are not clamped at one, and remain `None`
without a window. They are request-counter estimates, separate from billed
summarizer usage. For example, a 200,000-token window and input counts of
172,000 → 72,000 produce ratios of 0.86 → 0.36 and `freed_tokens=100_000`.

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

A `Harness` without a plugin in the `context` slot compacts nothing, and
`session.compact()` returns `None`.

## Replace the context strategy

Pass a [`ContextStrategy`](../reference/sdk.md#context-strategy) to
`Agent(context=...)`, list it in a `Harness`, or use `session.mount(strategy)`
for a temporary replacement. A custom strategy takes over request preparation,
overflow recovery and manual compaction. The default tool output limit of
32,000 characters applies unless the composition configures another limit.

Run the [offline policy comparison](examples.md) with
`uv run python -m examples.applications.12_compaction_policies`.
