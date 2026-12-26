# Voice agents

`VoiceAgent` puts a voice in front of an `Agent`. OpenAI's GPT-Live model holds the
conversation and delegates work to your agent, which is the text-based backend with
its own model, tools, approvals and session. Install the extra and set
`OPENAI_API_KEY`:

```bash
uv add 'harnessed[openai,openai-live]'
```

## Start a conversation

The browser sends a WebRTC offer and receives the answer. Both are plain strings,
and your application transports them. Audio flows directly between the browser and
OpenAI. Harnessed ships no web server and no browser code.

```python
from collections.abc import Awaitable, Callable

from harnessed import Agent
from harnessed.events import ApprovalNeededEvent, ToolExecutionStartedEvent
from harnessed.integrations.openai_live import SpeechEvent, Voice, VoiceAgent, VoiceResult

agent = Agent(model="openai-responses:gpt-6.1-terra", plugins=[Calendar()])
voice = VoiceAgent(agent, voice=Voice.MARIN, instructions="You are Nova, friendly and brief.")


async def converse(offer: str, send_answer: Callable[[str], Awaitable[None]]) -> VoiceResult:
    async with voice.stream(offer) as stream:
        await send_answer(stream.sdp_answer)
        async for event in stream:
            match event:
                case SpeechEvent(speaker=speaker, text=text):
                    print(f"{speaker}: {text}")
                case ToolExecutionStartedEvent(call_id=call_id):
                    print("Working:", call_id)
                case ApprovalNeededEvent(request_id=request_id):
                    await stream.session.approvals.allow(request_id)
    return await stream.result()
```

The stream carries the same events as [`session.stream()`](streaming.md), for every
turn of the conversation, plus the speech events below. Instead of a
`RunResultEvent`, `SessionStatusChangedEvent` reports when the agent is running or idle.

`instructions` describe how the voice speaks. The instructions of the `Agent` stay
with the agent. `VoiceAgent` tells the voice which tools the agent has and when to
hand over to it. [Every one of these prompts](#configure-the-prompts) can be replaced.

## Read the transcript

GPT-Live delivers short text fragments of both speakers, without marking where a
sentence or a turn ends. The integration assembles them into utterances. An
utterance ends when its speaker pauses, the other side takes over or the agent
receives the request.

| Need | API |
| --- | --- |
| Finished utterances | `SpeechEvent(speaker, text, start_ms, end_ms, utterance_id)` |
| Live captions | `SpeechDeltaEvent` with the same fields; append its `text` to the caption with that `utterance_id` |
| Moment the voice delegates to the agent | `DelegationEvent(delegation_id, offset_ms)` |
| Everything said so far | `stream.transcript` |
| The transcript after the end | `(await stream.result()).transcript` |

`speaker` is `Speaker.USER` or `Speaker.VOICE`. Times count from the start of the
conversation. The speakers can overlap, so keep one caption per `utterance_id`. Transcripts
order utterances by their start.

These events are published in the session. A plugin of the agent reacts to them like
to any other event, and a `SessionStore` finds finished utterances in `commit.events`:

```python
from harnessed import Plugin, hook
from harnessed.integrations.openai_live import SpeechEvent


class Minutes(Plugin):
    @hook(SpeechEvent)
    def write(self, event: SpeechEvent) -> None:
        print(f"[{event.start_ms / 1000:.1f}s] {event.speaker}: {event.text}")
```

`Transcript` is the same assembly without a voice stream. Pass it `SpeechFragment` values
from a source of your own; it returns the events and performs no I/O.

## How the voice and the agent work together

GPT-Live reports that it delegates, but not what the user wants. That follows from
the transcript. For the length of a conversation, `VoiceAgent` mounts plugins in the
session:

| Plugin's task | What it does |
| --- | --- |
| Transcribe | Assembles fragments into utterances and publishes the speech events |
| Start the agent | Turns the transcript into a request when a `DelegationEvent` arrives |
| Answer | Passes the agent's answers, failures and pending approvals to the voice |

You do not list them in `Agent(plugins=...)`, so the same agent serves written and
spoken conversations.

When the voice delegates, the agent gets the user's words since the last request
as a user message. If the voice spoke in between, the dialogue follows as context, so
"the first one" stays understandable. The words of the voice never count as an
instruction from the user.

Speech during a running turn steers that turn. A correction such as "no, Friday"
reaches the agent before its next model request. The voice speaks final answers and
failure notices. Text alongside tool calls, explicit progress parts and
`ToolContext.progress()` updates from delegated tools reach the voice as silent
context. The voice can use that context in later answers, so keep secrets out of
progress updates. The agent's private reasoning stays with the agent.

## Configure the prompts

All texts have defaults. Replace the ones you need:

```python
from harnessed.integrations.openai_live import Announcements, VoiceAgent, VoiceInstructions

voice = VoiceAgent(
    agent,
    instructions=VoiceInstructions(
        persona="You are Nova, friendly and brief.",
        backchannels="Stay silent while the user speaks.",
        interruptions="Stop at once and listen until the user has finished.",
        delegation=VoiceInstructions().delegation + "\n\nNever name a price yourself.",
    ),
    answer_instructions="Answer in at most two sentences. Name the currency of a price.",
    announcements=Announcements(approval="Please confirm {action} in the app."),
)
```

| Argument | Who reads it | Content |
| --- | --- | --- |
| `instructions` | The voice | `persona`, `backchannels`, `interruptions`, `capabilities` and `delegation` |
| `answer_instructions` | The agent, during the conversation | How to read transcripts and phrase spoken answers |
| `announcements` | The voice, when it happens | `approval`, `unfinished` and `not_heard` |

Your text replaces the default. To extend a default, start from it, as `delegation`
does above. The default delegation rules keep the voice from guessing results, so
cover that if you write your own.

A string for `instructions` sets the persona and keeps the other defaults.
`capabilities` lists the agent's tools unless you describe them yourself, for example
when the agent works mainly with skills. An empty section is left out, and an empty
announcement is not spoken. The voice may rephrase announcements in the user's
language.

Override `render()` to write the whole prompt of the voice yourself:

```python
from collections.abc import Sequence

from harnessed.integrations.openai_live import VoiceInstructions
from harnessed.models import ToolDefinition


class Script(VoiceInstructions):
    def render(self, tools: Sequence[ToolDefinition]) -> str:
        names = ", ".join(tool.name for tool in tools)
        return f"You are Nova. Delegate to the backend for: {names}."
```

## Approvals

An action that needs approval is announced to the user and appears as an
`ApprovalNeededEvent`. Answer it in your interface with `stream.session.approvals`.
A spoken "yes" does not grant an approval, because a transcript can be wrong. This
holds for every prompt.

## Continue a session

Without `session=`, each conversation opens its own session and closes it afterwards. Work
that is still running then is aborted. Pass a session to keep the history:

```python
async with agent.session() as session:
    await session.run("My customer number is 4711.")
    async with voice.stream(offer, session=session) as stream:
        await send_answer(stream.sdp_answer)
        await stream.result()
    await session.run("Send me a summary of our conversation.")
```

Speech that never became a request is added to the session at the end. A turn that is
still running continues. A session has one voice conversation at a time.

## Ends and errors

Leaving the `async with` block ends the conversation. `stream.result()` returns a
`VoiceResult` with the `VoiceEndReason`, `duration_seconds` and the transcript.
`result.usage` is the latest cumulative OpenAI usage, including `active_seconds`
and `paused_seconds` when reported. It is `None` if no usage arrived. Check
`result.closed` for the original `session.closed` event. It is `None` when the
stream ended locally without confirmation from OpenAI.

A dropped connection to OpenAI resumes and does not repeat speech. If it cannot
resume, the conversation ends, and both the iteration and `stream.result()` raise
`ProviderUnavailable`. A conversation that cannot start raises a `ProviderError`, such
as `AuthError`.

## Options

`voice` takes a `Voice`, such as `Voice.MARIN` or the German `Voice.JUNI`, and `model` a
`VoiceModel`. Both also accept a string for names the enums do not list yet. The
delegation prompt needs `gpt-live-1.1` or later.

`provider_options` passes further
[session settings](https://developers.openai.com/api/docs/guides/live-conversations)
to OpenAI, such as `{"speech_eagerness": "low"}` for users who pause often. Invalid
values for `audio`, `client` and `delegation` raise a `ConfigError` before the start. This
option asks the voice to speak first:

```python
text = "Greet the user now in English and ask how you can help. Then pause and listen."
greeting = {"role": "developer", "content": [{"type": "input_text", "text": text}]}
voice = VoiceAgent(agent, provider_options={"input": [greeting]})
```

The browser's data channel is closed by default, so a page cannot steer the voice.
Set `client` in `provider_options` to open it. Pass `client=AsyncOpenAI(...)` to use
your own configuration; `VoiceAgent` leaves that client open.

Run `uv run --extra openai-live python -m examples.applications.25_voice_agent` for a
simulated conversation without audio, network access or credentials.
