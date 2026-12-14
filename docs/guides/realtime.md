# Realtime agents

Install `harnessed[realtime]` and pass a provider name to `RealtimeLoop`.
Keep your agent's instructions, tool plugins, approvals and hooks. A session
opens its own provider connection on the first typed turn or microphone chunk.

```python
import asyncio

from harnessed import Agent, Plugin, tool
from harnessed.integrations.realtime import RealtimeLoop


class Venue(Plugin):
    @tool(readonly=True)
    def room(self) -> str:
        """Find the room for today's workshop."""
        return "Room 12, second floor"


async def main() -> None:
    agent = Agent(loop=RealtimeLoop("google:gemini-3.8-live"), plugins=[Venue()])
    async with agent.session() as session:
        result = await session.run("Where is today's workshop?")
        print(result.text)


asyncio.run(main())
```

| Provider | Loop argument | Environment | Microphone / speaker |
| --- | --- | --- | --- |
| Gemini Live | `"google:gemini-3.8-live"` | `GOOGLE_API_KEY` | 16 / 24 kHz |
| GPT Realtime | `"openai:gpt-realtime-2.1"` | `OPENAI_API_KEY` | 24 / 24 kHz |
| GPT Live | `"openai:gpt-live-1"` | `OPENAI_API_KEY` | 24 / 24 kHz |

## Choose when to delegate

With `RealtimeLoop(model)`, the realtime model answers directly and can call
the outer agent's tools. To give work to a regular model, set both
`delegate_to` and `mode`. The outer `Agent(model=...)` slot never enables
delegation. The same choice works with each provider above.

```python
backend = Agent(
    model="openai-responses:gpt-5.4",
    instructions="Check the venue directory before giving a room number.",
    plugins=[Venue()],
)

agent = Agent(
    loop=RealtimeLoop("google:gemini-3.8-live", delegate_to=backend, mode="always"),
)
```

- **`always`** routes each typed request or final microphone transcript to
  the backend with the prepared conversation. The backend decides which
  tools to call. The speaker gets the reviewed answer and no tools.
  Allow at least two parent steps for routing and speech. The local routing
  step records a `Step.ActionEvent` and makes no provider request. The fork
  uses the messages returned by `PrepareRequest` and `PrepareDelegation`.
- **`on_demand`** lets the voice answer directly, use the outer agent's
  tools or call `ask_backend(task)`. Each backend call receives only the
  task the voice composed. Include any relevant context in the task.
  A direct answer incurs no SDK backend call.

For a backend without application tools, pass a model name or a `Model`
directly. The modes also accept `DelegationMode.ALWAYS` and
`DelegationMode.ON_DEMAND` from `harnessed.integrations.realtime`.

```python
agent = Agent(
    loop=RealtimeLoop(
        "openai:gpt-realtime-2.1",
        delegate_to="openai-responses:gpt-5.4",
        mode="on_demand",
    ),
)
```

Put private tools, instructions, hooks and approvals on the backend agent.
The outer agent can gate `RealtimeLoop.ask_backend` with its own approvals
and review the result with `ReviewToolResult`. Each call runs in a supervised
child session with up to eight steps and a 180-second timeout. Inspect
`session.children` and `session.tree_usage` for runs and combined usage.

Speech is generative and wording can vary. In `always` mode the adapter
suppresses playback of spontaneous microphone replies. The provider still
receives microphone audio and may bill for those replies. GPT Live's own
Responses delegation remains active independently of `delegate_to`.

## Save a spoken answer

The [WAV example](../../examples/applications/25_realtime.py) prints the final
transcript and writes the reply to a new file. Run one command from the checkout
with the corresponding provider key. Each command opens a billable session.

```bash
uv run --extra realtime python -m examples.applications.25_realtime google:gemini-3.8-live gemini.wav
uv run --extra realtime python -m examples.applications.25_realtime openai:gpt-realtime-2.1 realtime.wav
uv run --extra realtime python -m examples.applications.25_realtime openai:gpt-live-1 live.wav --idle-audio
```

Add `--delegate-to` and `--mode` to give the room tool to a backend agent.
For this example set both `GOOGLE_API_KEY` and `OPENAI_API_KEY`.

```bash
uv run --extra realtime python -m examples.applications.25_realtime google:gemini-3.8-live answer.wav --delegate-to openai-responses:gpt-5.4 --mode always
```

GPT Live needs continuous audio input to speak, including when you type.
With a microphone, keep sending samples during playback. Without a microphone
you can opt into streaming **billable silence** until you close the session.
The example's `--idle-audio` flag selects this configuration.

```python
from pydantic_ai.realtime.openai_live import OpenAILiveModelSettings

from harnessed.integrations.realtime import RealtimeLoop
from harnessed.models.pydantic_ai import PydanticAIRealtime

settings = OpenAILiveModelSettings(openai_live_idle_audio=True)
loop = RealtimeLoop(PydanticAIRealtime("openai:gpt-live-1", settings=settings))
```

`PydanticAIRealtime` also accepts a configured PydanticAI realtime model.
GPT Live uses a delegated Responses model for instructions and tool calls.
Configure its backend with `openai_live_delegation` and voice instructions
with `openai_live_instructions`.

## Connect a microphone and player

Feed little-endian mono PCM16 at `live.input_sample_rate`. Read
`live.audio()` once before sending input. Play the chunks at
`live.output_sample_rate`. The application owns the audio devices and should
pace the input in real time. This function takes a stream of microphone
chunks and an async playback function.

```python
import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable

from harnessed import Agent
from harnessed.integrations.realtime import RealtimeLoop


async def play(chunks: AsyncIterator[bytes], write: Callable[[bytes], Awaitable[None]]) -> None:
    async for chunk in chunks:
        await write(chunk)


async def talk(
    agent: Agent, microphone: AsyncIterator[bytes], write: Callable[[bytes], Awaitable[None]]
) -> None:
    async with asyncio.TaskGroup() as tasks, agent.session() as session:
        live = session.plugin(RealtimeLoop)
        tasks.create_task(play(live.audio(), write))
        async for chunk in microphone:
            await live.send_audio(chunk)
```

Keep the microphone open for the conversation. Ending its iterator closes
the session and finishes playback. A slow player can lose the oldest buffered
chunks. Handle `SpeechStartedEvent` from `harnessed.integrations.realtime`
to flush your playback device on user speech. GPT Realtime also accepts
`await live.interrupt(played_ms=...)` to truncate output at the playback
position. Gemini Live and GPT Live manage interruption themselves.

## What the runtime records

A spoken transcript enters the session as one user turn. The provider has
already heard the audio. The adapter matches the corresponding answer even
when it arrives first. Leave input transcription enabled. The log holds
messages, tool calls, reviewed results and response usage. Audio stays on
the connection. Usage can exclude separate transcription, connection time
and reports received after a tool batch, so use the provider's billing data
for total cost.

The loop calls [`ActiveTurn.exchange()`](plugins.md#write-your-own-loop) for
voice replies and `ActiveTurn.delegate()` for local routing in `always` mode.
Tool validation, approvals, hooks and step limits run through the shared
runtime. Media flows independently while a tool runs. A provider
can withdraw an outstanding tool batch. Cancelling a turn cannot undo a tool
side effect that already happened.

Microphone samples reach the provider before input hooks run. Apply any
required audio filtering before `send_audio()`. The PydanticAI adapter
buffers early audio until the matching transcript is admitted. Rejected input
discards the buffered reply and resets the channel. This can add latency
while input transcription finishes. Step hooks apply to the transcript and
the admitted tool catalog. `ToolRequirement.no_tool()` removes available
tools for the response. A call outside the allowed set fails before execution.
Model-stream hooks, structured output and automatic model-based compaction
do not apply to realtime exchanges.
A changed prompt, tool catalog or shortened history can require a new
connection seeded with the conversation so far.
