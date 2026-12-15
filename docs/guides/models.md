# Provider integration

Harnessed uses the [PydanticAI Direct API](https://ai.pydantic.dev/direct/). It
retains its own loop, tool registry, policies and session log. There is no second
native HTTP client, retry base class or SSE parser to configure.

## Assistant text in streams and results

A model can emit a progress update and an answer in the same step. Each
`Text.DeltaEvent` carries a `text_part` when the model identifies the part.
Its `index` belongs to the event's `message_id`. Deltas with the same index
extend that part. Its optional `purpose` is `TextPurpose.PROGRESS` or
`TextPurpose.ANSWER`. OpenAI Responses supplies this distinction through
assistant message phases. Other models can stream plain text and leave the
purpose unspecified.

For example, a voice client can skip explicitly marked progress while speaking
ordinary text as it arrives:

```python
from harnessed.events import Text
from harnessed.models import TextPurpose

async with session.stream("What is the temperature?") as stream:
    async for event in stream:
        if isinstance(event, Text.DeltaEvent):
            if event.text_part is None or event.text_part.purpose is not TextPurpose.PROGRESS:
                await speak(event.text)
```

A completed or interrupted `AssistantMessage` stores plain text or an ordered
tuple of `AssistantTextPart` values in `content`. Its `text` includes all
visible parts. Its `answer_text` joins explicitly marked answer parts with a
newline, falling back to unmarked parts if there is no explicit answer. A
progress-only message has empty answer text. `RunResult.text` and native
structured-output validation use this same projection. Tool calls, reasoning
and the loop's decision to continue have their own contracts.

## Choose a model

Start with a `provider:model` string. Harnessed selects the PydanticAI adapter
automatically; no PydanticAI imports or model constructors are needed:

```python
import asyncio

from harnessed import Agent


async def main() -> None:
    agent = Agent(model="openai-responses:gpt-6.1-terra")
    result = await agent.run("Explain the Voyager missions.")
    print(result.text)


asyncio.run(main())
```

Install `harnessed[openai]` and set `OPENAI_API_KEY` for this example. Other
provider extras are `harnessed[anthropic]`, `harnessed[google]` and
`harnessed[typesafe]` for [decision models](#decision-models). DeepSeek uses
the OpenAI-compatible integration and the `openai` extra.

Choose the configuration form that fits your application:

| Need | Configuration |
| --- | --- |
| Select a provider and model | `Agent(model="openai-responses:gpt-6.1-terra")` |
| Configure generation defaults or adapter options | `PydanticAIModel("provider:model", settings=GenerationSettings(...))` |
| Configure a native provider or client | `PydanticAIModel(native_model)` |

Import `PydanticAIModel` from `harnessed.models.pydantic_ai` and
`GenerationSettings` from `harnessed.models` when
you need them. `Agent` also accepts an object implementing the structural
`harnessed.models.Model` contract for custom integrations and test models.

Use `PydanticAIModel(native_or_string, context_window=...)` when you need to
explicitly override context-window metadata. Otherwise the adapter uses the native
model profile. Unknown windows remain unknown; configure `Context(max_tokens=...)`
when a budget policy needs an explicit limit. The loop does not assume 128k.
When both are set, the `ReActLoop` value wins for that agent.

Replacing the `Model` service during a session updates the model name and inferred
context window for subsequent requests and compaction. An explicit `ReActLoop`
context window continues to take precedence; removing the replacement restores
the previous model's metadata. Model selection belongs to this configured object,
not to `ModelRequest`. Each `Model.RequestedEvent.model` records the selected
`ModelInfo` snapshot; changing a request cannot change the configured model.

## Settings and ownership

Configure immutable defaults on the model with `GenerationSettings`:

```python
from harnessed import Agent
from harnessed.models import GenerationSettings
from harnessed.models.pydantic_ai import PydanticAIModel

model = PydanticAIModel(
    "anthropic:claude-sonnet-5-5",
    settings=GenerationSettings(max_tokens=4096, temperature=0.2),
)
agent = Agent(model=model)

async with agent.session() as session:
    result = await session.run(
        "Explain this repository.",
        settings=GenerationSettings(max_tokens=512),
    )
```

`model.settings` exposes the defaults. Per-turn settings override concrete values;
`None` inherits the configured value, and `temperature=0` is a real override.
Overrides do not mutate a shared model. They are stored with the inbox item and
live turn and apply to every step of that turn. Supply overrides again for the next turn. Model-service
replacement uses the new model's defaults for subsequent requests.

The adapter snapshots native model defaults at construction, applies its own
`GenerationSettings`, then applies per-turn settings. The runtime resolves this
configuration before compaction, budget checks and request logging. The effective
limit lives only in `ModelRequest.settings.max_tokens`; `StepLimit` configures
the number of model steps, not generation defaults.

Provider-specific options use `GenerationSettings(provider_options={...})`. This
mapping must contain JSON values, is frozen recursively, and merges by key.
`max_tokens` and `temperature` must use their typed fields and cannot be repeated
inside `provider_options`. Support for individual settings depends on the model;
providers validate their own supported options. Construct clients and provider
objects outside the settings configuration.

Session scopes enter and exit the native model's resource context for both provider
strings and explicitly wrapped PydanticAI models:

```python
from harnessed import Agent

async with Agent(model="openai-responses:gpt-6.1-terra").session() as session:
    result = await session.run("Explain this repository.")
```

PydanticAI keeps its own HTTP client open until the last active model context
exits and recreates it when the model is reused. Overlapping sessions can share
the same model. An optional outer `async with model:` keeps the client open across
sessions. Explicitly supplied HTTP or provider SDK clients remain caller-owned;
manage those clients yourself. Standalone adapter requests and streams also enter
the model context and exit it on completion, failure or cancellation.

Provider cache behavior comes from native settings, not generic message offsets:

```python
# Inside an async session using an Anthropic model:
# await session.run("Review", settings=GenerationSettings(provider_options={
#     "anthropic_cache_instructions": True,
#     "anthropic_cache_tool_definitions": True,
# }))
```

These controls are covered by offline native-provider request tests. Usage keeps
input, output, cache-read, cache-write and available reasoning counters separate.
A cache hit rate is cache-read tokens divided by input tokens; a cache write is not
a cache miss. Missing optional counters remain unknown when usages are combined.

## Native provider configuration

Construct a native PydanticAI model when you need to configure a provider or
supply your own client, then wrap it explicitly:

```python
from pydantic_ai.models.openai import OpenAIResponsesModel
from pydantic_ai.providers.openai import OpenAIProvider

from harnessed import Agent
from harnessed.models.pydantic_ai import PydanticAIModel

native_model = OpenAIResponsesModel(
    "gpt-6.1-terra",
    provider=OpenAIProvider(base_url="https://gateway.example.com/v1"),
)
agent = Agent(model=PydanticAIModel(native_model))
```

Replace the example gateway URL with your OpenAI-compatible endpoint and set
`OPENAI_API_KEY` for that endpoint. For model selection alone, use the string
form shown above. Native models must
be wrapped before passing them to `Agent`. See [provider failures and retries](#provider-failures-and-retries)
for an example with a caller-owned client.

## Provider-native tools

Some providers run tools on their own servers, such as web search or code
execution. Pass PydanticAI's native tool objects to the adapter:

```python
from pydantic_ai.native_tools import WebSearchTool

from harnessed.models.pydantic_ai import PydanticAIModel

model = PydanticAIModel("anthropic:claude-sonnet-5-5", native_tools=[WebSearchTool()])
```

They are sent with every request. The provider executes them inside one model
response, so they never become harnessed tool calls: no policy, approval or
`tool.*` events apply. Their calls and results are stored in the assistant
message's provider state and replayed unchanged in later requests. Which tools a
provider supports is decided by PydanticAI and the provider.

For OpenAI Responses, `CodeExecutionTool` enables the hosted Code Interpreter.
It runs in a provider container outside the harness workspace. Enable it only
when provider-side execution without local approval is appropriate.

```python
from pydantic_ai import CodeExecutionTool

from harnessed.models.pydantic_ai import PydanticAIModel

model = PydanticAIModel(
    "openai-responses:gpt-6.1-terra",
    native_tools=[CodeExecutionTool()],
)
```

[Server-side compaction](compaction.md#server-side-compaction-with-openai-responses)
is configured independently through `Context`.

## Decision models

A decision model answers typed questions about the text in front of it, each
with a probability, and writes no text. PydanticAI maps a step onto those
questions, so a decision model fills the model slot like a language model. The
loop, tools, approvals and session records stay the same.

```python
from typing import Literal

from pydantic import BaseModel, Field

from harnessed import Agent, Plugin, tool


class Handling(BaseModel):
    """Decide how the request was handled."""

    done: bool = Field(description="Was the request carried out?")


class Lamp(Plugin):
    @tool
    def dim(self, direction: Literal["up", "down"]) -> str:
        """Change the brightness of the lamp by one level."""
        return f"dimmed {direction}"


agent = Agent(
    model="typesafe:jev-latest",
    instructions="Bring the lamp to the state the user describes.",
    plugins=[Lamp()],
)

# Inside an async function:
# result = await agent.run("Make the lamp brighter", output=Handling)
# print(result.output.done)
```

Install `harnessed[typesafe]` and set the provider's credentials for this
example. Any PydanticAI `DecisionModel` works through `PydanticAIModel(native)`.
The [offline example](https://github.com/mathisarends/harnessed/blob/main/examples/applications/25_decision_model.py)
runs the same flow against a rule-based backend.

Each step asks one pick-one question: which tool, or the output type, the text
calls for. The fields of the picked route are asked beside it.

| Part of the agent | What the decision model receives |
| --- | --- |
| Output type passed as `output=` | One question per field: a `bool` is a yes/no, a `Literal` or `Enum` of strings a pick-one. The field description is the question. |
| Output type docstring | What picking the output means. Without one, the instructions say it. |
| Tool | One option of the pick, described by its description. Its arguments are filled like output fields. |
| Tool argument with [`ToolParameter(choices=...)`](tools.md#parameter-choices) | A pick-one among the values the plugin offers at this step, each with its description. |
| System prompt | Instructions that frame every question. It is not part of the judged text. |
| Latest user message | The text to judge. Earlier messages and the calls made since go along beside it. |

A turn needs an output type, because the model cannot end it with text. A
request without one raises `ConfigError` before anything is sent. This also
applies to compaction summaries, so leave those to a text model, for example
with `Compaction(llm=...)`. Where a text model would write a reserved summary,
the turn ends without another request: at the token reserve with
`StopReason.TOKEN_BUDGET` and at a reserved final step with
`StopReason.MAX_STEPS`. The result is not `completed` and has no output.

The model can only fill closed arguments. When it picks a tool with a free-form
argument such as `str`, the step raises `HandOffError` with the picked `route`
and its `probability`. To let the model fill a string that is known only while
the turn runs, such as the ID of a record, close the argument with
[`ToolParameter(choices=...)`](tools.md#parameter-choices). A set with more
values than the model accepts in one question cannot be filled either, so keep
a large set short in the method that returns it. Set
`GenerationSettings(provider_options={"decision_route_threshold": 0.8})` to
raise the same error for a pick below that probability. The error ends the turn
like other [provider failures](#provider-failures-and-retries).

A tool that has returned is not offered again until the next user message. A
decision model judges the text and does not know it already made a call, so it
would pick the same tool again. To use a tool repeatedly, show the changed
state as a user message before each step. The offline example calls
`event.session.observe()` in `PreStep` and sets
[`context=CurrentState(past_steps=1)`](context.md#show-only-the-current-state)
to send the goal, the previous action and its result, and the new lamp reading.
This follows PydanticAI's mapping and can change with it.

The probabilities of each pick are stored with the assistant message, under
`provider_state.data["provider_details"]`. To test an agent offline, script
its replies with `ScriptedModel`, which works for either kind of model.

## Usage and costs

Every result reports the tokens and cost of its turn. `cost` is in US dollars,
and `None` means it is unknown:

```python
# Inside an async session:
# first = await session.run("Summarize the file")
# print(first.usage.cost, first.usage.total_tokens)
# print(session.usage.cost)       # every turn of this session
# print(session.tree_usage.cost)  # including subagent sessions
```

PydanticAI models report a cost when
[genai-prices](https://github.com/pydantic/genai-prices) knows the model. Each
request is recorded as a `Model.UsageRecordedEvent` with the `model` that served it
and a `purpose` of response or compaction, so costs can be split by model:

```python
from harnessed.events import Model

# result comes from session.run(...).
for event in result.events:
    if isinstance(event, Model.UsageRecordedEvent):
        print(event.model.name if event.model else None, event.purpose, event.usage.cost)
```

A total is `None` as soon as one of its requests has no cost, so a partial sum
is never reported as the whole. Two optional tools from the `harnessed[pricing]`
extra close such gaps and keep prices current:

```python
from harnessed import Agent
from harnessed.integrations.pricing import Pricing, live_prices

# my_model is a custom Model whose ModelInfo names a model genai-prices knows.
agent = Agent(model=my_model, plugins=[Pricing()])

# In the application's lifespan, refresh prices hourly in the background.
with live_prices():
    ...
```

`Pricing()` sets the cost of usage that has none from the current price data.
It keeps a cost the model reports, starts no thread and makes no network call. A
model that genai-prices does not know keeps `cost=None`; pricing never fails a
request. `live_prices()` downloads new prices now and every hour until it exits,
from the genai-prices default source (`genai-prices.pydantic.dev` since
genai-prices 0.3).
Downloads never block a request, and a failed one keeps the last prices. Enter
it once per application rather than per session. It also updates the costs that
PydanticAI models report. For another URL or interval, use
`genai_prices.UpdatePrices` directly.

A cost is set once, when the usage is recorded. Later price changes do not
change the cost of requests that were already recorded. To use prices of your
own, such as negotiated rates, write a plugin for the `PriceUsage` hook:

```python
from dataclasses import replace

from harnessed import Plugin, hook
from harnessed.hooks import Next, PriceUsage
from harnessed.models import ModelUsage


class NegotiatedRates(Plugin):
    @hook(PriceUsage)
    async def price(self, event: PriceUsage, next_: Next[ModelUsage]) -> ModelUsage:
        usage = await next_()
        if event.model is None or event.model.name != "in-house":
            return usage
        return replace(usage, cost=usage.total_tokens * 0.000_002)
```

Anthropic bills cache writes with a one-hour lifetime at a higher rate.
`cache_write_1h_tokens` counts them as part of `cache_write_tokens`.

## Custom models

Custom `Model` implementations expose `info: ModelInfo`, immutable
`settings: GenerationSettings`, `request(ModelRequest) -> ModelResponse`, and
`stream(ModelRequest)` as an asynchronous context manager. Set
`ModelInfo(..., supports_text_output=False)` for a model that only answers
typed questions, so the runtime ends a turn at a reserved summary instead of
asking it for text. The configured object
selects the model; the request carries messages, tools, resolved settings, an
optional output schema and a `tool_requirement`. Map the requirement to the
provider's tool choice and send `tools` unchanged so the cached prefix survives.
A model that cannot force a call may leave the choice to the model; a
`ToolPolicy` hook enforces the order. See
[requiring a tool](tools.md#require-a-tool-for-the-next-step) and the [offline model example](https://github.com/mathisarends/harnessed/blob/main/examples/plugin_authoring/18_models.py).

Custom `ModelStream` implementations expose a `usage` property containing the
cumulative `ModelUsage` snapshot, or `None` while usage is unknown. Keep this
snapshot readable after interruption or cleanup. The runtime records it once when
a stream fails or is aborted; successful requests use the final response's usage.

## Wrap or replace an agent model stream

Plugins can intercept the agent loop's stream with `StreamModel` from
`harnessed.hooks`. Its waterfall result is an
`AbstractAsyncContextManager[ModelStream]`. Calling `await next_()` obtains the
downstream manager; without another handler it is `event.model.stream(event.request)`.
Return the manager unopened so the runtime owns entry, consumption and exit:

```python
from collections.abc import AsyncGenerator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from time import monotonic

from harnessed import Plugin, hook
from harnessed.hooks import Next, StreamModel
from harnessed.models import ModelStream


class StreamTiming(Plugin):
    @hook(StreamModel)
    @asynccontextmanager
    async def stream(
        self, event: StreamModel, next_: Next[AbstractAsyncContextManager[ModelStream]]
    ) -> AsyncGenerator[ModelStream, None]:
        downstream = await next_()
        started = monotonic()
        try:
            async with downstream as stream:
                yield stream
        finally:
            print(event.request_id, "stream seconds:", monotonic() - started)
```

The decorator order matters: `@hook(StreamModel)` registers the context-manager
factory produced by `@asynccontextmanager`. This is the same method shape as a
custom `Model.stream()` implementation; no nested factory is needed.

Install it with `Agent(model=..., plugins=[StreamTiming()])`. To replace the
transport, open your application's stream and yield it without calling `next_()`.
For example, a WebSocket tunnel can send `event.request` and expose remote chunks
through `ModelStream`. The plugin owns its connection and wire protocol; no
WebSocket dependency is required by Harnessed. A wrapper that changes chunks must
also keep `response()` consistent with those chunks and forward cumulative `usage`.

`event.session` is the restricted `SessionContext`, `event.model` is the selected
model, and `event.request_id` correlates the stream with `Model.RequestedEvent` and
its completion. The hook runs after request logging, output preparation, budget
checks and stored-image resolution. Its request contains transport-ready images
and effective settings; the audit request keeps stored asset references. Put
request changes in `PrepareRequest` so constraints, budgets and audit records
include them. Replacing a transport retains the configured model's identity and
capabilities; configure a different `Model` when those change.

The runtime still consumes chunks, schedules application tools and records usage,
diagnostics and the final assistant message. Context managers must release their
resources on success, failure and cancellation, propagate exceptions, and keep
`stream.usage` readable after exit. Use `try/finally` for cleanup when entry itself
fails or is cancelled. The hook applies once per agent-loop model invocation,
including runtime retries; provider-internal retries remain inside that stream.
Standalone `Model.request()` / `Model.stream()` calls and compaction summarizer
requests do not dispatch it. This is a control hook, not a durable or UI event.

## Streaming tool calls

Custom models can emit `ModelChunk(tool_call_start=ToolCallStart(index, name, call_id))`
and `ModelChunk(tool_call_delta=ToolCallDelta(index, arguments, name, call_id, mode))`.
These types and `ToolArgumentsMode` are exported by `harnessed.models`. Starts
reset a response-local part index; deltas carry current name/ID metadata and
either appended JSON text or a replacement snapshot. The PydanticAI bridge
translates native part events immediately, including interleaved calls and
object argument patches.

Preview chunks never add executable calls to a response. Supply completed
`ModelChunk(tool_call=...)` values and the authoritative `ModelResponse` as before.
The runtime waits for stream completion before scheduling tools. Invalid raw
JSON remains `MalformedArguments`, including its original text, rather than
being converted into executable placeholder arguments. See the
[UI preview contract](streaming.md#preview-tool-arguments).

## Content and errors

The bridge supports text, thinking, function calls, and user/tool-result image URLs or data URLs.
Native assistant response state is preserved in the log, including reasoning
signatures needed on later tool rounds and replay. `Assistant.provider_state` is
`ProviderState | None`, with `format`, `version`, `provider`, `model` and frozen
`data`. The adapter writes format `pydantic-ai.response`, version 1. An incompatible
format, version, provider or configured model is rejected before sending. To
discard that state deliberately, use `replace(message, provider_state=None)`;
unsigned reasoning is not replayed. This is a model-switch decision, not automatic
conversion of signed history.

Editing an assistant's content, reasoning or tool calls while retaining its original
`provider_state` raises `InvalidRequest` before sending. Clear `provider_state` when
replacing history; this deliberately discards the original provider signatures.

Audio/video output, native file handles and resumable hosted operations are not
currently exposed by the Harnessed request contract. Unknown response parts fail
explicitly rather than being silently removed. [Structured answers](structured-output.md) use the native JSON-schema
channel or a final-answer tool according to the model profile.
See [multimodal tool results](tools.md#multimodal-results) for text/image policies.

Authentication, rate limiting, context overflow, invalid requests and provider
unavailability map to provider-independent errors in `harnessed.errors`. A step
that a [decision model](#decision-models) leaves to another model maps to
`HandOffError`.
Mock-HTTP DeepSeek and Anthropic round trips cover this boundary without
credentials or live remote calls.

## Provider failures and retries

Harnessed has no general provider retry policy of its own. Retries come from the provider SDK client
that PydanticAI uses; the OpenAI and Anthropic clients retry connection errors,
429 and 5xx responses twice by default. Supply your own client to change that:

```python
from anthropic import AsyncAnthropic
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.providers.anthropic import AnthropicProvider

client = AsyncAnthropic(max_retries=5)
model = AnthropicModel("claude-sonnet-4-5", provider=AnthropicProvider(anthropic_client=client))
agent = Agent(model=PydanticAIModel(model))  # the caller owns this client
```

`OpenAIProvider(openai_client=AsyncOpenAI(max_retries=...))` works the same way.

When a request still fails, `run()` raises the mapped error, for example
`RateLimited` with `retry_after` and `status_code`. Completed steps stay in the log,
and the failed turn ends as `TurnOutcome.ABORTED`. The session returns to `IDLE`,
so it remains usable. The failed user message stays in history and is not queued
again. To retry, send a short follow-up such as `run("continue")` instead of
repeating the original prompt, which would duplicate it in history.

### Report observed SDK attempts

Adapters can carry typed diagnostics in `ModelChunk(diagnostic=...)`, or await
`report_model_diagnostic(...)` from public SDK callbacks. The callback path also
works during `Model.stream()` context entry, before the stream yields, and during
SDK backoff. Both paths reach the same request-scoped runtime observer. Import
the diagnostic values and helpers from `harnessed.models`:

```python
from harnessed.models import (
    ModelAttemptStarted,
    ModelRetryScheduled,
    RetryReason,
    report_model_diagnostic,
)

# In the adapter's awaited callbacks, when these facts are actually observed:
await report_model_diagnostic(ModelAttemptStarted(attempt=1, max_retries=2))
await report_model_diagnostic(
    ModelRetryScheduled(
        attempt=1,
        max_retries=2,
        reason=RetryReason.RATE_LIMIT,
        status_code=429,
        delay_seconds=0.5,
    )
)
# After backoff, immediately before the actual second attempt:
await report_model_diagnostic(ModelAttemptStarted(attempt=2, max_retries=2))
```

Do not implement another retry loop just to emit diagnostics. Report a scheduled
retry only after the SDK/adapter decided to retry, and a start only when it
actually starts. An attempt is numbered from one. `retry_count` is derived as
`attempt - 1`; scheduling retains the count of the last started attempt. Limits
exclude the initial attempt; unknown counts or limits remain `None`.

The runtime closes an attempt as `RETRYING` when it receives a retry decision and
closes the last running attempt on success, failure or cancellation. An adapter
can explicitly report `ModelAttemptFinished(outcome=..., attempt=...)`, including
`ModelAttemptOutcome.EXHAUSTED` when it observes retry-budget exhaustion. It must
not emit another start after text, reasoning, tool previews or completed calls. The
runtime rejects such replay and preserves the partial response.

A public HTTP request hook can report actual starts even if the SDK exposes no
retry-decision hook. A subsequent observed start closes its predecessor as
`RETRYING`; no scheduled event or delay is invented. Maintain the attempt counter
per request/task when instrumenting a shared client, rather than globally.

Use structured `RetryReason`, optional `status_code` and `delay_seconds` for
diagnosis. Do not send prompts, credentials, raw response bodies or exception
strings as diagnostic payloads. These metadata never become assistant content.
Callbacks must be awaited and propagate cancellation; they are scoped per task
and request, so a shared model does not mix concurrent sessions' counters.

The PydanticAI bridge does **not** inspect private SDK retry methods or install
HTTP hooks. Its default internal SDK retries remain unobserved. Without supplied
instrumentation, the runtime emits a final `Model.AttemptFinishedEvent` with
`attempt=None`, `retry_count=None` and `max_retries=None`; it never claims that
one Harnessed request equals one HTTP attempt. Supply instrumented SDK clients
using public callbacks, or an adapter that emits diagnostic chunks, when your
provider exposes these facts. If no suitable hook exists, counts stay unknown.

Standalone model users can bind the same callback with
`with model_diagnostics(async_sink):` around `model.request(...)` or the whole
`async with model.stream(...)` scope. `report_model_diagnostic` outside a scope
does nothing. See [streaming retry activity](streaming.md#model-and-retry-activity)
for the public events and runtime recovery counters.
