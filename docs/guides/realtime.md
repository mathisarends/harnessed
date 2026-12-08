# Realtime speech

A realtime model, such as OpenAI's gpt-realtime or Gemini Live, holds a live
connection and speaks its replies. The `Realtime` integration makes such a model
the session's model. The loop, tools, approvals, events and session records work
as they do with any model: the provider keeps the conversation and the audio, and
the session keeps the record.

Install the `realtime` extra. Gemini Live also needs the `google` extra:

```bash
uv add 'harnessed[realtime]'
```

```python
from harnessed import Agent
from harnessed.integrations.realtime import Realtime
from harnessed.models.pydantic_ai import PydanticAIRealtime

voice = PydanticAIRealtime("openai:gpt-realtime-2.1", settings={"openai_voice": "marin"})
agent = Agent(model=Realtime(voice), instructions="Answer in one sentence.")
```

`Realtime("openai:gpt-realtime-2.1")` takes the model name directly when the
provider's defaults suffice. `PydanticAIRealtime` resolves the name through
PydanticAI. Its `settings` are PydanticAI realtime settings, including
provider-specific ones such as the voice.

## Text turns

`session.run("What time is it?")` sends the text to the provider's conversation,
which answers it. The reply's transcript is the assistant message, and its tool
calls run through the session's tools and approvals. Their results go back to the
provider, which answers them in the next step.

## Spoken turns

Send microphone audio with `send_audio()` and play `audio()`, both mono PCM16 at
the model's sample rates. The provider detects where a spoken turn starts and
ends, and replies on its own:

```python
import asyncio

from harnessed.integrations.realtime import Realtime, SpeechStartedEvent

# speaker and microphone stand for the application's audio devices.
async with agent.session() as session:
    realtime = session.plugin(Realtime)

    async def speak() -> None:
        async for chunk in realtime.audio():  # at realtime.output_sample_rate
            speaker.play(chunk)

    async def interrupt_playback() -> None:
        async for event in session.subscribe(transient=True):
            if isinstance(event, SpeechStartedEvent):
                speaker.stop()
                await realtime.interrupt()

    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(speak())
        tasks.create_task(interrupt_playback())
        async for chunk in microphone(rate=realtime.input_sample_rate):
            await realtime.send_audio(chunk)
```

Once the transcript of a spoken turn is final, it becomes a user message that
starts a turn, or steers the running one. That turn's step records the reply the
provider started for the spoken turn, so the transcript arrives after the reply
has begun without delaying it. Turns, tool calls, usage and events of spoken and
typed turns are the same.

`SpeechStartedEvent` is a transient event: the user started speaking, so stop
playing the reply. `interrupt()` stops the reply and drops its audio that
`audio()` has not yet yielded. `interrupt(played_ms=...)` tells a provider that
supports it how much of the reply the user heard, so its conversation keeps only
that. The session's record keeps the whole reply.

## The connection

Each session holds one connection. It opens on the first step or the first
`send_audio()`, seeded with the session's history, instructions and tools. A
later step reuses it and sends only the messages the provider lacks.

The provider receives instructions and tools when the connection opens, so a step
whose system prompt or tool catalog changed opens a new connection, seeded with
the history so far. So does a step after compaction or another change that removes
messages the provider holds, and a step after the connection was lost. A spoken
turn whose reply was cut off by a new connection is sent again as text.

Realtime models answer only their session's steps. A request outside a step,
such as a compaction summary, raises `ConfigError`, because it would speak into
the live conversation. Give compaction a text model with
`Context(compaction=Compaction(llm="openai:gpt-4.1-mini"))`.

## Limits

- Turns with an output type are not supported.
- User messages are sent as text; images raise `ConfigError`.
- The provider's turn detection must answer spoken turns, which is the default.
  A step waits 30 seconds for a reply to start before it raises `ProviderError`.
- A reply the provider starts for a turn that ends without a transcript plays,
  but no step records it.
- The record keeps a reply that the user interrupted in full.
