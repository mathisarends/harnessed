# Prompt caching

Providers reuse a cached prompt up to its first difference from an earlier request.
Between two compactions, a Harnessed request repeats the previous one and adds to its
end, so a long session pays the full input price only for what is new.

## What goes where

| Content | Example | Place in the request |
| --- | --- | --- |
| Fixed | System prompt, instructions of the agent's plugins | At the start, unchanged |
| Changes occasionally | Mounted plugins, facts from `Rules`, skills after compaction | Appended once per change |
| Changes at every step | Budget hints, a page snapshot | At the end, only in that request |

Append content of the last kind with `append_message()` in a
[`PrepareRequest` hook](context.md#enrich-one-model-request). Inserting it further up,
or editing earlier messages there, makes the provider process everything behind that
place again. A changed tool list has the same effect;
[tool search](tool-search.md#why-the-prompt-cache-survives) keeps it stable.

[Compaction](compaction.md#who-writes-the-handoff) asks for its handoff at the end of the
same conversation, so the provider reads the history it replaces from the cache. The next
request starts a new prefix after the system prompt.

`CurrentState` and `LatestObservationOnly` drop earlier messages on purpose. They send
less, and the provider reuses less.

## Provider settings

`PydanticAIModel` asks the provider to cache the tools, the system prompt and the
conversation. Claude caches nothing without this request. It bills a cache write at
1.25 times the input price and a read at a tenth of it: a single request costs
slightly more, a conversation costs less from its second request on. Models without a
cache setting ignore it.

Messages that only one request contains stay behind the cached part.
`ModelRequest.stable_messages` counts the messages before them.

Any cache setting in `provider_options` replaces this default, including settings of a
single provider such as `anthropic_cache_instructions`:

```python
from harnessed.models import GenerationSettings
from harnessed.models.pydantic_ai import PydanticAIModel

uncached = PydanticAIModel(
    "anthropic:claude-sonnet-5-5",
    settings=GenerationSettings(provider_options={"cache": False}),
)
one_hour = PydanticAIModel(
    "anthropic:claude-sonnet-5-5",
    settings=GenerationSettings(provider_options={"cache": "1h"}),
)
```

## Find out why a prefix changed

`ModelRequestedEvent.prefix_change` names the first reason why a request does not
extend the previous one, and is `None` when it does:

```python
from harnessed import Agent
from harnessed.events import ModelRequestedEvent


async def report(agent: Agent) -> None:
    async with agent.session() as session:
        await session.run("Review the changes.")
        for event in session.events:
            if isinstance(event, ModelRequestedEvent) and event.prefix_change:
                print(event.request_id, event.prefix_change)
```

| `PrefixChange` | Cause |
| --- | --- |
| `MODEL` | Another model answers |
| `TOOLS` | The tool list or a tool's schema changed |
| `OUTPUT` | The output schema changed |
| `SYSTEM_PROMPT` | The agent's own instructions changed |
| `COMPACTION` | A summary replaced earlier messages |
| `MESSAGES` | Earlier messages were edited or left out |

Model spans carry the value as `harnessed.prefix_change`. It compares what Harnessed
sends. A provider can still miss its cache, for example after an entry expired, so
compare it with the [recorded usage](models.md#usage-and-costs).
