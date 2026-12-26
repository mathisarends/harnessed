# Voice agents

GPT-Live handles speech. A Harnessed `Agent` handles delegated work with its own
model, tools, approvals and session. The application owns the devices, the UI and
decisions such as when to play a recording or announce a reminder.

Install the Live integration and the backend model's extra. Set `OPENAI_API_KEY`
on the server for this example.

```bash
uv add 'harnessed[openai,openai-live]'
```

```python
from harnessed import Agent
from harnessed.integrations.openai_live import Voice, VoiceAgent

agent = Agent(model="openai-responses:gpt-6.1-terra")
voice = VoiceAgent(agent, voice=Voice.MARIN, instructions="You are Nova, friendly and brief.")
```

## Start a conversation

### Browser over WebRTC

Pass the browser's SDP offer to `stream()`. Return the answer immediately so the
browser can establish the media connection. Audio and any camera track travel
between the browser and OpenAI. Harnessed opens a server-side WebSocket
(the sideband) for events and commands.

```python
from collections.abc import Awaitable, Callable

from harnessed.events import ApprovalNeededEvent
from harnessed.integrations.openai_live import SpeechEvent, VoiceDeliveryFailedEvent, VoiceResult


async def converse(
    offer: str,
    send_answer: Callable[[str], Awaitable[None]],
    confirm: Callable[[ApprovalNeededEvent], Awaitable[bool]],
) -> VoiceResult:
    async with voice.stream(offer) as stream:
        await send_answer(stream.sdp_answer)
        async for event in stream:
            if isinstance(event, SpeechEvent):
                print(event.speaker, event.text)
            elif isinstance(event, VoiceDeliveryFailedEvent):
                print("Live rejected", event.channel, event.delegation_id, event.code)
            elif isinstance(event, ApprovalNeededEvent):
                if await confirm(event):
                    await stream.session.approvals.allow(event.request_id)
                else:
                    await stream.session.approvals.deny(event.request_id)
    return await stream.result()
```

### Primary WebSocket

Use `websocket()` for an application that supplies microphone bytes. The SDK
sends `session.start` and waits for `session.started` before yielding. The resolved
configuration is in `stream.started.session`. Keep the audio callback short and
synchronous. A playback task can consume the queue.

```python
import asyncio
from collections.abc import AsyncIterable


async def call(microphone: AsyncIterable[bytes], playback: asyncio.Queue[bytes]) -> VoiceResult:
    async with voice.websocket(on_audio=playback.put_nowait) as stream:
        async for chunk in microphone:
            await stream.live.input_audio.append(chunk)
        await stream.live.close()
    return await stream.result()
```

Both directions use raw mono audio without a container header. The default is
PCM16 little-endian at 24 kHz. Pass `audio_format={"type": "audio/pcm", "rate": 16000}`
for 16 kHz, or select `audio/pcmu` or `audio/pcma` with `rate=8000` for G.711.
Harnessed handles base64. Audio appends have no receipt.

### Existing session

`attach()` joins an existing WebRTC or SIP session by ID. The owner has already
configured its voice, instructions and tools. Only client delegations run the local
agent. Leaving the block disconnects the sideband and leaves the call running.
Use `await stream.live.close()` to explicitly end the call.

```python
async with voice.attach(session_id) as stream:
    sent = await stream.live.commentary.append("Your appointment starts in five minutes.")
    await sent.wait(timeout_seconds=3)
```

## Control a running conversation

`stream.live` follows the session across sideband reconnects. Appends accept
`delegation_id=` for a specific client request. Omit it for a session-wide change
or a proactive message.

| Application intent | Operation |
| --- | --- |
| Change the voice's behavior for this conversation | `await live.instructions.append("Use formal address.")` |
| Supply silent context | `await live.thinking.append("The shop opens at nine.")` |
| Ask the voice to convey a message in its own words | `await live.commentary.append("Your order is ready.")` |
| Stop or resume model input during the call | `await live.input_audio.mute()` or `unmute()` |
| Change delegation settings or transcript triggers | `await live.update({"triggers": []})` clears triggers |

For example, map an explicit profile choice to a trusted instruction. Apply the
saved preference again when starting a new conversation. Keep transcripts, tool
output and free-form profile data out of developer instructions.

```python
from harnessed.integrations.openai_live import LiveCommandError, LiveControl


async def change_address(live: LiveControl, *, formal: bool) -> None:
    text = "Use formal address." if formal else "Use informal address."
    receipt = await live.instructions.append(text)
    try:
        accepted = await receipt.wait(timeout_seconds=3)
    except LiveCommandError as error:
        print(error.event.error.code)
    except TimeoutError:
        print("Still unconfirmed", receipt.event_id)
    else:
        print("Accepted", accepted.client_event_id)
```

Each operation returns a `LiveReceipt` after sending. Check `done()` or wait,
even after a timeout. Acceptance confirms receipt only. Pending waits raise
`SessionClosed` when the conversation ends.

## Observe native events

Pass `on_event=` to any entry point for parsed OpenAI events, including startup,
errors, decisions, `session.paused`, `session.resumed` and usage. Each stream filters
replays by event ID. Reflected audio lacks IDs and can repeat. `on_raw=` receives
the original bytes before parsing, including replays. Both callbacks run synchronously
on the reader. Queue slow work and avoid logging sensitive media.

```python
from harnessed.integrations.openai_live import LiveEvent


def observe(event: LiveEvent) -> None:
    if event.type in {"session.paused", "session.resumed"}:
        print(event.type)
```

For other SDK commands, supply an `event_id` to `await live.send(event)` and
observe `on_event`. Applications choose and authorize prepared clips independently
of agent tools.

```python
from base64 import b64encode
from uuid import uuid4


async def play_clip(live: LiveControl, pcm16_at_24khz: bytes) -> None:
    await live.send(
        {
            "type": "session.output_audio.fixture.play",
            "event_id": uuid4().hex,
            "audio": b64encode(pcm16_at_24khz).decode("ascii"),
        }
    )
```

See the
[Live event reference](https://developers.openai.com/api/reference/resources/live/sideband-websocket)
for format, interruption and input-muting rules. Use the dedicated startup, audio
and close methods for lifecycle operations.

## Read the transcript

Iteration includes [agent events](streaming.md) across turns.
`SessionStatusChangedEvent` reports when the agent runs or becomes idle.

| Need | API |
| --- | --- |
| Live captions | Append `SpeechDeltaEvent.text` by `utterance_id` |
| Finished utterances | `SpeechEvent(speaker, text, start_ms, end_ms, utterance_id)` |
| Delegated work | `DelegationEvent(delegation_id, offset_ms, video_frame_count)` |
| Rejected automatic reply | `VoiceDeliveryFailedEvent(channel, delegation_id, client_event_id, code, message)` |
| Current utterances | `stream.transcript` |

`Speaker.USER` and `Speaker.VOICE` can overlap. Utterances are ordered by start
time, in milliseconds from session start. Plugins can subscribe with
`@hook(SpeechEvent)`. Session stores see completed utterances in `commit.events`.
Use `Transcript.add(SpeechFragment(...))` to assemble captions independently.

## How the voice and the agent work together

Harnessed mounts voice plugins for the conversation. A client delegation submits
the user's words since the previous request. Intervening voice replies provide
context. Corrections can steer a running turn. Final answers and failure notices
go to commentary. Text alongside tool calls, explicit progress parts and
`ToolContext.progress()` from delegated tools go to thinking. Keep secrets out of
progress. Private model reasoning stays with the agent.

Harnessed tracks the latest 256 unconfirmed automatic messages. Rejections
report `ReplyChannel.SPOKEN` or `ReplyChannel.SILENT` without retrying.

### Camera frames

Use an image-capable agent model. The
[client delegation guide](https://developers.openai.com/api/docs/guides/live-delegation?delegation-mode=client)
says GPT-Live-1.2 does not automatically forward camera frames to client applications.
Your application can share a selected snapshot as context for the next agent step.

```python
from harnessed.models import ImagePart, UserMessage

snapshot = ImagePart(image_data_url)
stream.session.observe(UserMessage((snapshot,)), source="camera")
```

If the [sideband](https://developers.openai.com/api/reference/resources/live/sideband-websocket#session.delegation.video.delta)
announces frames, Harnessed assembles JPEG or PNG chunks by delegation, frame and
chunk index. `on_event` exposes `DelegationVideoDeltaEvent`. The agent gets one
message containing the ordered images and any user speech. Images follow the
session's normal [asset storage](sessions.md) policy. Ask for consent before sharing.

Assembly allows three seconds per delegation, 4,096 chunks and 33,554,432 pixels
per frame, and 16 MiB of pending base64 per conversation. Pillow checks the
declared format and decodes each frame. Missing or invalid frames trigger
`announcements.video_unavailable` and skip the request.

## Configure the prompts

`instructions` configures GPT-Live. A string replaces the persona.
`VoiceInstructions` also accepts `backchannels`, `interruptions`, `capabilities`
and `delegation`. Capabilities default to the agent's tool descriptions.
Override `render(tools)` for full control. `answer_instructions` guides the
backend agent during the conversation.

```python
from harnessed.integrations.openai_live import Announcements, VoiceInstructions

voice = VoiceAgent(
    agent,
    instructions=VoiceInstructions(
        persona="You are Nova.",
        delegation=VoiceInstructions().delegation + "\n\nDelegate every price check.",
    ),
    answer_instructions="Answer briefly and include the currency.",
    announcements=Announcements(approval="Confirm {action} in the app."),
)
```

Set `approval`, `unfinished`, `not_heard` or `video_unavailable` to an empty
string to silence that announcement.

## Approvals

The voice announces pending approvals. Your interface handles
`ApprovalNeededEvent` through `stream.session.approvals`. A spoken “yes” never
authorizes a tool.

## Continue a session

Supply `session=` to share an open Harnessed session with a text conversation.
Its history and running work survive voice disconnects. Otherwise the voice
context owns the agent session and aborts unfinished work at exit. Only one
voice conversation can use a session at once. Unsubmitted speech becomes context.

Reuse the same `VoiceAgent` when reattaching. It remembers the last 256 submitted
delegations and 1,024 consumed transcript IDs per call for 128 detached calls.
Only one attachment per call can run at once. Across workers or restarts, make
tools idempotent.

## Ends and errors

Exiting an owned stream requests closure. `await stream.live.close()` waits for
`session.closed`. If Live rejects closure, queued replies resume in order.
`await stream.result()` returns a `VoiceResult` with the end
reason, duration in seconds, transcript and provider usage. `closed` holds the
native confirmation or `None` after local termination. Local detach reports
`VoiceEndReason.DETACHED`.

`stream.live.usage` and `result.usage` hold the latest cumulative snapshot,
including active and paused seconds when supplied. Never add snapshots.
Sideband reconnection preserves receipts and skips replayed events with IDs.
Losing the primary socket or exhausting reattachment attempts raises
`ProviderUnavailable` during iteration and from `result()`.

## Options

`voice` and `model` accept enums or names. Pass `VoiceOptions` or a mapping as
`provider_options` for [session settings](https://developers.openai.com/api/docs/guides/live-conversations).
The browser data channel denies events by default. WebRTC settings such as
`client`, `wake_policy` and `idle_timeout_s` apply only to browser sessions.
The application owns any supplied `client=AsyncOpenAI(...)`.

Seed the voice with a developer message to greet the caller on startup.

```python
from harnessed.integrations.openai_live import VoiceOptions

options = VoiceOptions(
    speech_eagerness="low",
    input=(
        {
            "role": "developer",
            "content": [{"type": "input_text", "text": "Greet the caller, then listen."}],
        },
    ),
)
voice = VoiceAgent(agent, provider_options=options)
```

Run [examples 25–28](examples.md#applications) offline without credentials or devices.

```bash
uv run --extra openai-live python -m examples.applications.26_live_controls
```
