# System prompts and changing context

Use `instructions=` for fixed rules, ordinary user messages for tasks, and
`PrepareRequest` hooks for information needed by the next model request. Append
a message to the session only when it belongs in conversation history.
`observe()` records time-bound text/image snapshots with their source and refs.

## Declare one instruction block per plugin

A configured plugin supplies its content through one synchronous method.
Return a string for an untitled section.

```python
from typing import override

from harnessed import Plugin


class Calculator(Plugin):
    @override
    def instructions(self) -> str:
        return "Use add for arithmetic instead of calculating mentally."
```

Return an `Instructions` value for a titled section, file, or session factory.
Return a tuple of strings and `Instructions` to contribute several sections.

```python
from typing import override

from harnessed import Instructions, Plugin, PluginConfig


class ObserveConfig(PluginConfig):
    screenshots: bool = True


class Observe(Plugin[ObserveConfig], slot="browser.observe"):
    @override
    def instructions(self) -> tuple[str | Instructions, ...]:
        state = Instructions(title="Page state", text="Use the latest observation.")
        if self.config.screenshots:
            return (state, "Use the screenshot for visual details.")
        return (state,)
```

The base method returns an empty tuple. Override it only when the capability
provides instructions. Static text can live in module constants; configuration
helpers can return content too. The method returns actual content, never section
references. It must be pure and use only recipe configuration, without injected
services or live activation state. A class docstring remains Python documentation.

## Plugin instructions are collected by default

An agent appends every selected plugin's instruction block after its own
`instructions=` text. No prompt configuration is needed:

```python
from harnessed import Agent

agent = Agent(
    instructions="You are a browser agent.",
    plugins=[Observe(config=ObserveConfig())],
)
print(agent.prompt)  # lists every section and the plugin it came from
```

Use `SystemPrompt` to group application instructions or choose a format. The
agent appends the same plugin blocks when you pass a string or a document.

```python
from harnessed import Agent, SystemPrompt
from harnessed.prompts import PromptFormat

agent = Agent(
    plugins=[Observe(config=ObserveConfig())],
    instructions=SystemPrompt("You are a browser agent.", format=PromptFormat.MARKDOWN),
)
```

Collection keeps complete instruction blocks in configured plugin-list order.
Dependency setup order never changes prompt order. Configuration providers run
once when constructing the agent; sessions reuse that content.

## Customize a plugin's instructions

Use the options the plugin author provides to select its instruction content.
In the `Observe` example, `screenshots=False` omits the screenshot guidance.
Supply application-wide instructions with `Agent(instructions=...)`.

```python
agent = Agent(
    instructions="Report the current page state before each action.",
    plugins=[Observe(config=ObserveConfig(screenshots=False))],
)
```

Use a `SystemPrompt` for multiple application sections. The same plugin
configuration determines its instructions when mounted at runtime.

## Compose content and select a renderer

For fixed text with distinct headings, pass a dictionary to
`SystemPrompt.from_sections()`. Each key becomes a Markdown heading in insertion
order. You can define the prompt once and reuse it across agents.

```python
from harnessed import Agent, SystemPrompt

review_prompt = SystemPrompt.from_sections(
    {
        "Role": "Review the proposed change.",
        "Method": "Read the diff and check the affected tests.",
        "Judgement": "Flag assumptions you cannot verify.",
        "Writing": "Lead with the most serious finding.",
    }
)

agent = Agent(instructions=review_prompt)
```

For repeated titles, untitled text, files or nested documents, pass the parts
directly to `SystemPrompt(*parts, format=PromptFormat.PLAIN)`. It accepts strings,
`Instructions` and nested documents. It drops `None` during construction and
raises `TypeError` for unsupported values. Rendering omits empty content and
keeps repeated sections.

```python
from harnessed import Agent, Instructions, SystemPrompt
from harnessed.prompts import PromptFormat

agent = Agent(
    instructions=SystemPrompt(
        "Be concise.",
        Instructions(title="Workspace", text="Keep changes focused."),
        SystemPrompt("Report the result."),
        format=PromptFormat.MARKDOWN,
    ),
)
```

| Format | Rendering |
| --- | --- |
| `PromptFormat.PLAIN` | Text separated by blank lines; titles are diagnostic metadata |
| `PromptFormat.MARKDOWN` | Optional `## Title` headings followed by content |
| `PromptFormat.XML` | Escaped `<section title="Title">...</section>` elements |

Both constructors accept `format=`. The outermost format controls nested
content and all collected plugin blocks.

## Files, session factories and inspection

`Instructions.from_file(path="AGENTS.md", missing_ok=True)` reads a file once per
opened session. `Instructions.from_factory(factory=callback, title="Catalog",
description="Read at session startup")` accepts an async callback taking the
session owner's `PluginScope` view from `harnessed`. Registrations and
cleanup belong to that session. The view provides resource, service and event
operations while composition and closure stay with the framework.
Return these values from `Plugin.instructions()` or include them in the
application's `SystemPrompt`. Configuration methods run once per agent.
These session-dependent content sources run once per opened session.

`print(agent.prompt)` lists the format, final section order, plugin origins and
previews. Files and factories show paths or descriptions. Inside a session,
`await session.prompt.render()` returns the instructions in force.

The instructions of the plugins an agent was built with are a session snapshot:
they stay unchanged, including while such a plugin waits for dependencies or is
suspended. `session.messages` exposes retained conversation input. Request-only
contributions are visible in recorded model requests, not in that conversation view.

## Instructions of runtime mounts

`async with session.mount(plugin)` treats the plugin like one listed when building
the agent. Its tools reach the next model request, and its instructions reach the
model in the session's prompt format. There is no delivery option to choose.

Instructions mounted before the first step join the system prompt, after the
agent's own text and in mount order. From then on the system prompt stays as it
is, and the next step appends every change to the conversation as a system message
naming the plugin:

| Change | Appended message |
| --- | --- |
| Mounted | `Instructions from 'Calendar':` and the text |
| Text changed | `These instructions from 'Calendar' replace the earlier ones:` and the text |
| Unmounted or suspended | `The instructions from 'Calendar' no longer apply.` |

Configuration providers and session factories run once per mount activation, and
their effects belong to the mount. A restart after a suspension evaluates them
again. Setup, provider, file or factory failures roll back the mount's
registrations and resources. Compaction keeps the latest of these messages for each
plugin and drops the earlier ones.

A mount is not restored when reopening a session; the next step then withdraws its
instructions. Mounting the plugin again with the same text appends nothing. Mount a
tools-only plugin when you need to select its tools independently of guidance in
another plugin. Plugin skills appear in a
[separate section](skills.md#skills-a-plugin-brings).

Appending keeps the [cached prompt](prompt-caching.md) valid. Use a
[`PrepareRequest` hook](#enrich-one-model-request) for request-only guidance.

Keep guidance about one tool's parameters, return values and normal use in that
tool's description. Use sections for rules spanning multiple tools, workflows or
the whole agent. Use `PrepareRequest` for changing runtime facts.


## Tasks are user messages

`run()`, `submit()` and `stream()` accept text or a `UserMessage`. Text is the
normal form; it becomes a user message. Include task background in that input:

```python
result = await agent.run("Review the login fix.\n\nTicket: Login currently returns HTTP 500.")
```

There is no `context=` keyword or automatic dictionary-to-prompt formatting.
Explicit `UserMessage` values support text/image parts and preserve their identity.
Files and images can also be supplied through `attachments=` as before.

## Enrich one model request

```python
from harnessed import Plugin, hook
from harnessed.hooks import Next, PrepareRequest
from harnessed.models import ModelRequest, UserMessage


class ProjectKnowledge(Plugin):
    @hook(PrepareRequest)
    async def enrich(self, event: PrepareRequest, next_: Next[ModelRequest]) -> ModelRequest:
        request = await next_()
        return request.append_message(UserMessage("Project knowledge: Run tests with pytest."))
```

`ModelRequest.append_message(message)` returns a new request. It retains the
original request and all its other fields, including tools, settings and the
output contract. It adds no labels or markup. The new message belongs to this
request; it does not enter session history or a conversation snapshot.

`await next_()` runs downstream hooks and returns their result. Appending after
that call composes contributions as the chain returns, from the inner hook to
the outer hook. Use the kernel's explicit priority rules when ordering matters.
After `PrepareRequest`, the SDK applies output constraints, compaction and
token checks, then records the final request before calling the model.

Use `event.session` for session data and dependency injection for services.
A plugin can use activation state to compute a contribution. Suspending or
removing the plugin stops its hook from contributing to future requests.

## Append a message without running the agent

```python
from harnessed.models import UserMessage

async with agent.session() as session:
    await session.append_message(UserMessage("The deployment failed at 14:20."))
    result = await session.run("Investigate the failure.")
```

`await session.append_message(message: UserMessage)` is a durable, additive
history write. It does not start work or wake an idle session. Every call adds a
message, including identical content. A configured store commits the message
before the method returns. Await the write before work that must see it.
The same method is available on the restricted `SessionContext` in hooks.

An ID still queued in the inbox cannot be appended: the operation raises
`ValueError` before changing history, assets or stored state. The queued run
remains executable and cancellable. Create a fresh `UserMessage` for additive
input instead of reusing a queued message or its ID.

Subsequent requests see the message until ordinary history compaction replaces
or removes it. It survives state export and stored-session reopening. It does
not change the system prompt or an already assembled request.

## Steering, observations and retrieval

`await session.steer("Focus on authentication first.")` adds input to the next
step of an active turn, or starts a turn while idle. It is an instruction to do
work, rather than a quiet history write. Concurrent runs queue separate turns.

For automatically captured browser/workspace state, a `PreStep` hook supplies an
ordinary `UserMessage` through `event.session.observe()`:

```python
from harnessed.models import ImagePart, TextPart, UserMessage

# Inside a PreStep hook, after capturing the browser:
event.session.observe(
    UserMessage((TextPart(browser_text), ImagePart(screenshot_url))),
    source="browser",
    refs=(snapshot_id,),
)
```

`observe(message: UserMessage, *, source: str, refs: Iterable[str] = ())` buffers
the latest pending snapshot for each source. Text, image-only content and mixed
content use the same message type. The SDK records source and refs separately
from the message content.

The next step records the message with its source, refs, turn and step. Its
message ID is preserved. Inline images are stored as asset references before
recording. Once recorded, text and images stay together in their history position;
later observations do not rewrite them. Unrecorded observations are not exported.
See [image assets](sessions.md#image-assets-and-memory).

Ordinary compaction removes old snapshots with their steps. Installing
`LatestObservationOnly()` explicitly retains only the newest recorded snapshot
per source. This can change the request prefix; retaining prior observations
lets later steps reuse an unchanged prefix. Neither policy guarantees provider
cache hits. Applications can retain the original observations by saving
`ObservationRecordedEvent` from `commit.events`.

After request hooks and compaction, `ObservationsIncludedEvent` identifies the
complete observations included in a `ModelRequestedEvent` with the same
`request_id`. Each receipt contains `source`, `refs`, `turn_id`, `step` and
`message_id`. Use it to acknowledge hints or correlate coordinate actions with
the screenshot delivered in that request.

Removing or changing a message, including dropping one of its images, removes
its original receipt. Matching text alone is not proof of inclusion. A receipt
records the final assembled request, not provider acceptance or model perception.

Large optional knowledge bases fit retrieval tools: injected services perform
the search when the model requests it, instead of adding all knowledge to every
request. Advice about one tool result can use `result.with_note(...)`.

## Show only the current state

Use `CurrentState` when the environment can report everything the agent needs
to see on each step. For example, a browser agent can send the current page
with the last three steps and their results.

```python
from harnessed import Agent, CurrentState

agent = Agent(
    model=model,
    plugins=[browser_controls],
    context=CurrentState(past_steps=3),
)
```

In the plugin's `PreStep` hook, publish the page with `session.observe()` as
above. On step six the model sees the system prompt, the task and any steering
from this turn, the assistant replies and tool results from steps three through
five, and the observations recorded for step six. Parallel tool calls and
their results count as one step. `CurrentState()` omits all past steps.
When the model corrects a rejected structured answer, the request also keeps
that answer with its validation feedback.

Each source needs to supply a complete snapshot on every step that needs it.
If a source is silent, its previous snapshot stays out of the request. Use
the default `Context()` for a conversation that relies on earlier messages,
page deltas or screenshots reused across steps.

`CurrentState` filters the request after `PrepareRequest` hooks and before
the input budget check. Request-only additions survive. The session keeps
its history, and `session.compact()` returns `None`. Use `max_tokens`,
`reserve_tokens` and `max_tool_output_chars` to set the same limits as
with `Context`.
