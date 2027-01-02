# Changelog

See the [compatibility policy](docs/releases.md) for API and storage guarantees.

## Unreleased

- [Compaction](docs/guides/compaction.md#who-writes-the-handoff) asks the session's model for
  the handoff as the next message of its own conversation. The provider reads the history
  from its prompt cache instead of receiving it again as text.
- Recent user messages stay word for word. `Compaction(keep_user_tokens=...)` sets the limit.
- `Compaction(native=True)` uses the provider's own compaction on OpenAI Responses and on
  Claude models with on-demand compaction. Other models write a handoff.
- `Compaction(tool=True)` gives the model the tool `compact_context` to choose the moment.
- A summary requests at most 32,000 output tokens from a model whose output limit is unknown,
  such as Claude. It previously requested up to the free space of the context window.
- `MCPTools(eager=("search",))` keeps single tools of an MCP server
  [eager](docs/guides/tool-search.md#choosing-eager-tools) when the agent uses tool search.
- The `pricing` extra accepts every genai-prices release below 1.0, so a new minor version
  no longer needs a Harnessed release.
- [Tool search](docs/guides/tool-search.md) loads exactly the tools whose names the model
  passes to `search_tools`, without similar matches and beyond `max_results`. A custom
  `search` function receives only the remaining queries.

### Breaking changes

- The summary stands after the kept user messages and before the retained steps, no longer
  directly after the system prompt. A session stored by an earlier release reopens in the
  new order.
- A `prompt` for `Compaction` without `model=` is now a request at the end of the
  conversation, not a system prompt. Write it so that it makes sense after the history.
- `DEFAULT_COMPACTION_PROMPT` describes only what a handoff contains. The labels of the text
  sections are explained next to the sections.
- A summary in `SessionState.history` can be an `AssistantMessage` with provider state.
- `RunResultEvent` only ends a UI stream. `EventRegistry` no longer lists it, and
  `session.emit()` rejects it. Its tag `run.result` stays reserved.
- Import `DockerSandboxRef` and `DockerCommands` from `harnessed.sandbox.docker` and
  `BubblewrapCommands` from `harnessed.sandbox.bubblewrap` instead of `harnessed.backends`.
- Import `SkillTools` from `harnessed`. The internal module `harnessed.skills.tools` is gone.
- `@tool(eager=True)`, `ToolSpec(eager=True)` and `MCPTools(eager=True)` replace
  `deferred=False`. Remove `deferred=True`, which had the effect of the default.
  `ToolDefinition.deferred` and `session.tools[name].deferred` keep their name.
- `MCPTools(tool_search_description=...)` replaces `search_description=`, and
  `MCPConfig.eager_tools` replaces `MCPConfig.deferred`.

## 0.42.0 (2026-12-29)

- In a local workspace, `delete_file` removes a symbolic link and leaves its
  target intact. `list_dir` and `glob` preserve link names, including broken links.
- `edit` leaves the file unchanged when matches overlap. For example, `aa`
  matches twice in `aaa`. Include more surrounding text to select one match.

### Breaking changes

Update imports for the new package layout. The installation extras stay the same.

- Import `DockerSandbox`, `BubblewrapSandbox`, `DockerSandboxInstance` and
  `Sandbox` from `harnessed.plugins` alongside `LocalWorkspace` and `CustomWorkspace`.
  Import workspace settings, snapshots, `SandboxRuntime` and `SandboxBusyError`
  from `harnessed.sandbox`.
- Replace `harnessed.filesystem` and `harnessed.shell` with `harnessed.backends`.
  Import `DockerSandboxRef` and `DockerCommands` from `harnessed.backends.docker`,
  `BubblewrapCommands` from `harnessed.backends.bubblewrap` and `SandboxError`
  from `harnessed.errors`.
- Replace `harnessed.integrations.opentelemetry` and `harnessed.integrations.pricing`
  with `harnessed.plugins.opentelemetry` and `harnessed.plugins.pricing`.
  Import the voice API from `harnessed.openai_live`.
- Use `harnessed.plugins` for `CallEnvelope` and `ToolOutputPreview`.
  Import `SpillStore` from `harnessed.plugins.output_preview`.

## 0.41.0 (2026-12-28)

- [Docker sandboxes](docs/guides/sandbox-lifetimes.md) can outlive a session.
  Use `temporary()` for a group of runs or `create()`, `connect()` and `remove()`
  to manage a container across requests. Save a Docker or Bubblewrap workspace
  with `snapshot()` and restore its files and directories in a fresh Docker container.
- [`DecideStep`](docs/guides/plugins.md#choose-the-next-step) lets plugins select
  a model for one step or schedule a tool batch directly. Local batches follow
  the usual approval and resume rules. Autopilot uses this hook and records
  local actions separately from model requests. OpenTelemetry turn summaries
  include the last local batch when the turn ends there.
- [`AgentTool`](docs/guides/subagents.md#offer-an-agent-as-a-tool) exposes a configured
  agent as a named tool with one `task` argument. It returns text or validated
  JSON and shares child-session limits and approval routing with `Subagents`.

## 0.40.0 (2026-12-26)

- [Plugins can supply files](docs/guides/workspace-files.md) when a sandbox opens.
  Return a `Directory` from `Plugin.workspace()` and omit `workspace=` on the
  sandbox. Restarting a contributor leaves the running sandbox and its files
  intact. Reusing a `JsonLines` node backed by an iterator preserves every row.
- [Shell and file services](docs/reference/sdk.md#workspace-providers-and-tools)
  accept shorter direct calls. `await shell.run(["git", "status"])` defaults to
  the workspace root and 30 seconds. File operations accept strings and `PurePath` values.
- When a turn fails during `session.stop()` and the session store fails too, the
  caller receives an `ExceptionGroup` with both errors instead of only the store's.
- [Voice agents](docs/guides/voice.md) support primary WebSockets, attachment to
  existing Live sessions and delegated camera frames alongside WebRTC.
  `stream.live` exposes typed commands, optional confirmations and cumulative
  usage. The integration routes explicit tool progress to silent context and
  keeps the provider's final close event on `VoiceResult`.
  Reattaching with the same `VoiceAgent` skips recently submitted delegations
  and their replayed transcript fragments.
  Streams and hooks receive `VoiceDeliveryFailedEvent` when Live rejects an
  automatic reply or progress update. If Live rejects a close request, queued
  replies resume in order. Detaching preserves unsubmitted corrections in shared
  sessions. The `openai-live` extra includes Pillow to validate camera frames
  before they reach the agent.

### Migration

1. Import `FileTools`, `ShellTools` and `FileAction` from `harnessed.plugins` in
   place of `Filesystem`, `Shell` and `FilesystemAction`. Update method references
   in policies and tests. Tool names, action values and `ShellAction` stay the same.
   The configuration in `harnessed.plugins.shell` is now `ShellToolsConfig`.
   Stored file grants and the Docker and Bubblewrap execution identifiers keep
   their existing identities, so matching calls can reuse remembered approvals.
2. Use `harnessed.filesystem.Filesystem` and `harnessed.shell.Shell` in annotations
   and `needs()` in place of `FilesystemBackend` and `ShellBackend`. Custom shells
   must accept `run(argv, *, cwd=Path(), timeout_seconds=30.0)`. Custom filesystems
   must accept `str | PurePath` for file and directory paths.
3. In `harnessed.shell`, replace `BackgroundShellBackend`, `NetworkShellBackend`
   and `ShellProcess` with `SupportsBackgroundCommands`, `SupportsNetworkCommands`
   and `RunningProcess`. In `harnessed.testing`, use `InMemoryFilesystem` in place
   of `InMemoryFS`.
4. Implement `SandboxRuntime` in place of `SandboxBackend`. The built-in
   implementations are now `DockerRuntime` and `BubblewrapRuntime`. Keep using
   `DockerSandbox` and `BubblewrapSandbox` in plugin lists. The plugin's
   `sandbox.config.workspace` can now be `None`. Use the resolved `SandboxConfig`
   passed to `start()` for the actual source.
5. Rename existing plugin methods or fields named `workspace`. The SDK reserves
   that name for file contributions. To retain a tool's wire name, put
   `@tool(name="workspace")` on the renamed method.

## 0.39.0 (2026-12-23)

- [OpenAI Responses](docs/guides/models.md#openai-responses-continuation)
  supports WebSocket transport through
  `OpenAIResponsesModelSettings(openai_transport="websocket")`.
- Eligible [parallel read tools](docs/guides/tools.md#cancellation-and-parallel-work)
  can start while the model is still streaming its answer.
- [Voice agents](docs/guides/voice.md): `VoiceAgent(agent).stream(offer)` from
  `harnessed.integrations.openai_live` lets users speak with an agent through
  OpenAI's GPT-Live. The conversation streams like a turn and adds finished utterances
  and live captions of both speakers. It requires `harnessed[openai-live]`.
- [Autopilot](docs/guides/autopilot.md): `Autopilot` from
  `harnessed.experimental.autopilot` lets a decision model such as TypeSafe's Jev take
  the routine steps of a task and hand the others back to the agent's model. Its usage is
  recorded with the new `UsagePurpose.DECISION`. It requires `harnessed[typesafe]`.
- [Code mode](docs/guides/code-mode.md): `CodeMode` from
  `harnessed.plugins.code_mode` lets the model combine several tool calls in one
  Python script. Every call keeps its approvals and hooks, and a failed script reports
  what it already changed. It requires `harnessed[code-mode]`.
- A tool can [call other tools](docs/guides/code-mode.md#call-tools-from-your-own-tool)
  with `ToolContext.call_tool()`. Tool events name the calling tool in
  `parent_call_id`. Nested calls share step capacity and resource keys. Their event
  copies respect output limits while scripts receive complete results.
- [Tool search](docs/guides/tool-search.md#before-the-first-search) lists deferred
  tools before the first search when the model lacks native hints. Plugins and MCP
  servers can supply a description to summarize a group of tools.
- [`SystemPrompt.from_sections()`](docs/guides/context.md#compose-content-and-select-a-renderer)
  builds a prompt from a mapping of titles to text, using Markdown headings by default.
- [Requests grow only at the end](docs/guides/prompt-caching.md)
  between two compactions, so providers can reuse the cached prompt. Instructions of
  a mounted plugin, replacements and withdrawals are appended to the conversation
  instead of changing the system prompt. `Rules` states each remembered fact once, and
  a loaded skill is repeated only after compaction removed it.
- [Prompt caching](docs/guides/prompt-caching.md#provider-settings) is on by default for
  PydanticAI models. Claude previously cached nothing without extra settings.
- `ModelRequestedEvent.prefix_change` and the `harnessed.prefix_change` trace attribute
  name the first reason why a request does not extend the previous one.
- System messages inside a conversation keep their place on every provider. Gemini and
  older Claude models receive them as tagged user text; they used to move to the front.
- SDK failures now derive from `HarnessedError`. New classes in `harnessed.errors`
  are `DeclarationError`, `RecordError`, `LifecycleError`, `NotFoundError`,
  `ExtraNotInstalled`, `ProcessStartError` and `SandboxTimeout`. Each one also
  derives from the builtin it replaces. `CommandTimeout`, `ToolError` and
  `SummaryError` also derive from `HarnessedError`. Import `NetworkUnavailable`
  from `harnessed.errors` for rejected network launches.
- `harnessed.context` exports the contracts for custom summarizers and token
  counters, and `harnessed.approvals` exports `Approver` and `CallbackApprover`.
- A sandbox command that reaches its timeout is stopped on its own. The
  [sandbox](docs/guides/sandboxes.md#approvals-and-cancellation) and its files stay
  available; before, a timeout closed the whole sandbox.
- `Shell(network_on_request=True)` lets the model ask for
  [network access for one command](docs/guides/network-requests.md)
  in an offline `DockerSandbox` with `run_command(argv, network=True, reason="...")`.
  Every request needs approval. Custom backends support it with `NetworkShellBackend`.
- Commands can [install tools](docs/guides/sandboxes.md#workspaces-networking-and-limits)
  into a running sandbox. `$HOME/.local/bin` is on `PATH`, npm, Go and Cargo install
  there, and Docker no longer mounts `/tmp` and copied workspaces with `noexec`.
- Plugins [bring command-line programs](docs/guides/executables.md)
  with `Executable("yt-dlp", install="uv tool install yt-dlp")`. A sandbox runs the line
  if the command is missing, other workspaces name it in the error. This replaces the
  experimental `Installables`.
- [Extensions](docs/guides/extensions.md#in-a-sandbox) work in a sandbox. The model
  writes to `.harnessed/extensions` in its workspace, and `load_extension` copies what
  it loads to the host directory. A version that cannot be mounted brings the previous
  one back, and an extension that cannot be restored stays listed with its `failure`.
- Development uses Smelt 0.34.0 with the shared House Policy. The configuration
  file is now `smelt.yml`.

### Migration

Review tools that declare both `readonly=True` and `parallel=True`. Leading
calls and their policy and execution hooks may run before the assistant message
is recorded. A failed response can discard a read. Keep these hooks safe to
repeat or remove `parallel=True` when execution must wait for the full answer.

Agents with [`ToolSearch()`](docs/guides/tool-search.md#choosing-eager-tools) now
defer ordinary plugin tools, registry tools and MCP servers by default. Keep
frequently used tools eager with `ToolSearch(eager=[Calendar.list_events])`
or declare `deferred=False` on a tool or server. Without `ToolSearch()`, all
schemas stay eager and `session.tools` reports `deferred=False` even for
explicit `deferred=True` declarations. Use `CodeMode(direct=[...])` separately to
keep a tool callable outside scripts.

Prompt caching changes what Claude bills: a cache write costs 1.25 times the input
price and a read a tenth of it. Set `provider_options={"cache": False}` in the model's
`GenerationSettings` to keep the previous behavior.

Instructions mounted after the first step no longer appear in the system message.
Look for them in the conversation, or read `await session.prompt.render()` for the
instructions in force. A custom `ContextStrategy` that sends the whole history sets
`keeps_history = True`; without it, loaded skills are repeated in its requests.

Use `RunSubmitter` from `harnessed` in place of `Turns`. Replace
`TurnResultEvent`, `EventKind.TURN_RESULT` and `turn.result` with
`RunResultEvent`, `EventKind.RUN_RESULT` and `run.result`. Import the event
from `harnessed.events.stream`.

Check `result.outcome` against `TurnOutcome` from `harnessed.events` for
`MAX_STEPS`, `TOKEN_BUDGET`, `TIMEOUT`, `STOPPED`, `ABORTED`, `DISCARDED`
and `REJECTED`. Interrupted turns retain `INTERRUPTED`. `result.stop_reason`
now describes the last answer and can be `None`. Use `result.completed`
for overall success.

Long constructor signatures now take grouped values:

| Before | Now |
| --- | --- |
| `Approvals(allow=..., ask=..., human=..., deny=...)` | `Approvals(rules=ApprovalRules(allow=..., ask=..., human=..., deny=...))` |
| `Approvals.auto(model=m, allow=..., human=..., deny=...)` | `Approvals.auto(model=m, rules=ApprovalRules(allow=..., human=..., deny=...))` |
| `Approvals(...).rules`, the resolved pairs | `Approvals(...).selectors` |
| `Compaction(at=0.7, fallback_tokens=n)` | `Compaction(trigger=at_ratio(0.7, fallback_tokens=n))` |
| `MCP(include_tools=, readonly_tools=, actions=, parallel=, deferred=)` | `MCP(tools=MCPTools(include=, readonly=, actions=, parallel=, deferred=))` |
| `MCP(startup_timeout_seconds=, call_timeout_seconds=, task_timeout_seconds=)` | `MCP(timeouts=MCPTimeouts(startup_seconds=, call_seconds=, task_seconds=))` |
| `DockerSandbox(executable=, runtime=, python=)` | `DockerSandbox(commands=DockerCommands(...))` |
| `BubblewrapSandbox(executable=, systemd_run=, systemctl=, python=)` | `BubblewrapSandbox(commands=BubblewrapCommands(...))` |
| `OTLPTracing(service_name=, endpoint=, resource_attributes=)` | `OTLPTracing(export=OTLPExport(...))` |

Use `Compaction(model=...)`, `.model` and `.with_model(...)` in place of
`llm=`, `.llm` and `.with_llm(...)`. The same field on `CompactionPolicy` is
now `model`. Omit `trigger=None` to select the default `at_ratio(0.8)`.

The `MCP` rows also apply to `MCP.http()` and `MCP.stdio()`.

Each public name has one import home:

- Import `RiskLevel`, `UserAuthorization`, `AssetValue`, `UsagePurpose`,
  `ToolArgumentsMode`, `ModelAttemptOutcome`, `RetryKind` and `RetryReason` from
  `harnessed.models`, no longer from `approvals`, `sessions` or `events`.
- Import `Workspace`, `SandboxLimits`, `SandboxError` and `NetworkAccess` from
  `harnessed.integrations.sandbox`, no longer from the Docker or Bubblewrap module.
- `harnessed.context.tool_output_limit` is now `harnessed.context.output_limit`;
  import `ToolOutputLimit` from `harnessed.context`.

Shell commands:

- Replace `Shell(background=True, background_timeout_seconds=300, max_background_commands=8)`
  with `Shell(background=BackgroundCommands(timeout_seconds=300, max_commands=8))`.
  Import `BackgroundCommands` from `harnessed.plugins`. A missing background timeout
  inherits the shell timeout. Set it explicitly to the previous maximum for long jobs.
- Replace `start_command(argv)` with `run_command(argv, wait_seconds=0)`.
  Move rules for `Shell.start_command` and `ShellAction.START` to `Shell.run_command`
  and `ShellAction.EXECUTE`. Reconcile any conflicting policies before upgrading.
  With background enabled, the default initial wait is ten seconds. Check for
  `command_id` before reading an exit code. Use `Shell()` for foreground-only work.
- Import `ProcessResult` in place of `ProcResult` from `harnessed.shell` and rename
  `proc_result` to `process_result` in `harnessed.plugins.shell`.

Other changes:

- Call a `ContextMeter` directly, `await meter(request)`, instead of
  `meter.measure(request)`. `ToolOutputLimit.apply(result)` is now `limit(result)`.
- Dataclasses are slotted. Read an event tag from an instance or
  `dataclasses.fields()`, because `SomeEvent.type` no longer returns it, and do
  not assign undeclared attributes. `ToolContext` is frozen; copy it with
  `dataclasses.replace()`.
- `ToolExecutionProvider.review_execution(action, arguments)` also receives the arguments
  of the call. Add the parameter to plugins that implement it.
- These parameters default to an empty mapping and no longer accept `None`. Omit the
  argument instead: `env` of `Sandbox`, `DockerSandbox` and `BubblewrapSandbox`,
  `resource_attributes` of `OTLPExport` and `otlp_provider()`, `provider_options` of
  `VoiceAgent`, `arguments` of `ToolContext.call_tool()`, `kwargs` and `extra`
  of `BindingPlan.bind()`, `files` of `InMemoryFS` and `responses` of `FakeShell`.
  An `OTLPExport` without attributes holds an empty mapping.
- `session.plugin()` raises `NotFoundError`, a `KeyError`, instead of a plain
  `LookupError`. Writing to a finished shell process raises `LifecycleError`, a
  `RuntimeError`, instead of `ValueError`.
- `SandboxConfig.env`, which a custom `SandboxBackend` receives in
  `start()`, is a read-only copy. Changing it raises `TypeError`; build a new
  mapping with `{**config.env, "NAME": "value"}` or `dict(config.env)`.
- Messages use `type` instead of `role`. Replace `message.role` with
  `message.type`; the values stay `Role` members. Stored messages and exported
  session states with `role` still open and are written with `type`, which earlier
  versions cannot read.
- `BoundService` and `UnboundService` in
  `harnessed.plugins.introspection` replace the boolean `bound` with
  `type: "bound"` or `type: "unbound"`. This also changes the JSON of
  `inspect_plugin` and `list_services`. Replace `service.bound` with
  `service.type is ServiceKind.BOUND` or `isinstance(service, BoundService)`.
- Reach a running sandbox with `box = session.plugin(sandbox)`:

  | Before | Now |
  | --- | --- |
  | `sandbox.services(session).shell` | `box.shell` |
  | `sandbox.services(session).filesystem` | `box.filesystem` |
  | `sandbox.export(session, source=..., destination=...)` | `box.export(source=..., destination=...)` |

  `SandboxServices` is removed. `DockerBackend` and `BubblewrapBackend` are internal;
  use `DockerSandbox` and `BubblewrapSandbox`, or `Sandbox(backend=...)` with your own
  `SandboxBackend`.
- `Installable`, `Installables` and `SANDBOX_SHELL` are removed. Rename
  `installables()` to `executables()`, import `Executable` from `harnessed`, and drop
  `Installables(...)` from the plugin list. `list_installables` and
  `ensure_installable` have no successor: install lines run before the plugin starts.

  | Before | Now |
  | --- | --- |
  | `Installable.uv("yt-dlp", "2025.1.1")` | `Executable("yt-dlp", install="uv tool install yt-dlp==2025.1.1")` |
  | `Installable.npm("prettier", "3.5.3")` | `Executable("prettier", install="npm install --global prettier@3.5.3")` |
  | `Installable.go("example.com/cli@v1.0.0")` | `Executable("cli", install="go install example.com/cli@v1.0.0")` |
  | `Installable.cargo("ripgrep")` | `Executable("rg", install="cargo install ripgrep")` |
  | `Installable.require("git")`, `Installable.apt("git")` | `Executable("git")`, with the package in the image |
  | `Installable.binary(url, sha256=digest)` | An install line with `curl` and `sha256sum -c` |
  | `Installable.custom("analyze", ensure=...)` | `Executable("analyze", install="...")` |
  | `Installable.pip("pandas")` | Run scripts with `uv run --with pandas`, or put the library in the image |
  | `Installable.bundled("bin/extract")` | No replacement; put the file in the image or the workspace |

  To decide which plugins may install, choose which ones to list, and ask for
  `ExtensionAction.LOAD` when the agent writes its own.
- `Extensions` no longer takes `source_roots`. Put modules an extension should reload
  into its directory, or install them as a package and restart to pick up changes.
  `harnessed.experimental.extensions` exports only `Extensions` and
  `ExtensionAction`; `unload_extension` drops an extension that no longer loads.
- A failed tool names the new class in the text the model reads, such as
  `ConfigError` instead of `ValueError`.

## 0.38.0 (2026-12-17)

### Highlights

- [`Agent`](docs/reference/sdk.md#agent) is the only entry point. It opens every
  session, and the application owns the resources its sessions share.
- [Resume after a crash](docs/guides/sessions.md#resume-after-a-crash). A turn
  interrupted by a crash waits for `session.resume()` and continues at the call
  it stopped at. Recorded tool results are reused, and only `readonly` and
  `idempotent` tools with an unknown outcome run again. The others report
  `ToolStatus.UNKNOWN`.
- [Sessions store state instead of events](docs/guides/sessions.md#persist-sessions-with-a-store).
  A commit holds the new messages and one small checkpoint. Stored documents
  carry no version: unknown fields are ignored, new fields get a default, and a
  checkpoint that cannot be read costs the started turn but not the conversation.
- `session.state()` works at any time, also while a turn runs or is paused.
- [Extensions](docs/guides/extensions.md) can declare custom events. Loading a
  new version releases the event tags of the old one.
- A saved session continues with
  [another model or provider](docs/guides/models.md). The new model receives
  text and tool calls without the previous model's signed reasoning.
- [Server-side compaction](docs/guides/compaction.md#server-side-compaction-with-openai-responses)
  lets OpenAI Responses compact during generation and supports an optional
  local summary fallback.
- Share a [token budget](docs/guides/sessions.md#set-limits-on-an-agent)
  across a delegation tree with `Agent(limits=Limits(...))`. Optional
  `BudgetHints()` warns at 80% and reserves the final 5% for a tool-free answer.
- Give `spawn`, `delegate` or `followup` a smaller `token_budget` for one run.
  Inspect `session.token_budget` for live usage and reservations.

### Added

- `@tool(idempotent=True)` declares a write that is safe to repeat. A call that
  a crash interrupted runs again on `resume()`, through the usual approval
  checks. `ToolSpec`, `ToolRegistry.tool()`, `ToolRegistry.register()` and
  `ToolInfo` carry the flag, and `ToolRegistry.retries_safely(name)` answers
  whether a tool is readonly or idempotent.
- `ToolStatus.UNKNOWN` marks a tool call that started but whose outcome was not
  recorded, after `resume()`, `abort()` or a lost checkpoint.
  `ToolExecutionStartedEvent.retryable` and the checkpoint's call record store
  whether the tool allowed a retry when the call started.

### Removed

- Decision models no longer fill the model slot. `HandOffError`, the
  `harnessed[typesafe]` extra and the adapter path for models that write no
  text are gone. The model slot expects a language model.
- `ToolParameter(choices=...)` and `ToolDisabledReason.NO_CHOICES` are removed.
  Tool definitions stay fixed for each activation, so a request no longer reads
  plugin state to narrow a parameter or hide a tool.
- `SessionRecovery`, `SessionSnapshot`, `SnapshotSeed`, `JournalEntry`,
  `JournalRequest`, `JournalExtension` and `session.recovery()` are gone, and
  with them the format versions and their conversion on every read.
- Custom recorded events are no longer stored with the session. A store receives
  them in `commit.events`.
- The versioned event record format is gone: `harnessed.events.codec` with
  `builtin_codec()`, and `EventRegistry.encode()`, `decode()` and `schema()`.
  Emitting a custom event no longer checks that it survives JSON or holds only
  immutable values, and registering one no longer requires a JSON schema.
- `OutputContract` is gone. Queued structured input and the open turn store
  only the key of their output type, its module and qualified name, and no JSON
  schema. The type registered now decides the schema and validation; a changed
  schema no longer blocks reopening.
- `SessionState.content_sha256` is gone.
- `StepLimit` is gone. [`Limits`](docs/reference/sdk.md#turn-limits) is the
  only policy for turn limits and resolves them in one place. Its `max_steps`
  stays a ceiling that a run can only lower. The new `default_steps` is a step
  limit that a run's `max_steps=` replaces, up to `max_steps`. `StepLimit`
  behaved like `default_steps`, so a run could raise it:

  ```python
  # StepLimit(max_steps=20) allowed 30 steps here, and so does default_steps.
  agent = Agent(model=model, limits=Limits(default_steps=20))
  await agent.run("Review the change", max_steps=30)  # up to 30 steps

  agent = Agent(model=model, limits=Limits(max_steps=20))
  await agent.run("Review the change", max_steps=30)  # up to 20 steps
  ```
- Checkpoints and session states no longer hold session events. The queued
  input, the open turn's start and output checks, a child's parent link,
  pending approval requests and remembered grants are stored as records of
  their own, so a changed event class leaves stored documents readable. A
  stored grant omits the arguments of the call it answered. `state.parent` and `checkpoint.parent` name the parent's
  `session_id`, `turn_id` and `call_id` without the `parent_` prefix.
- The stub generator `harnessed.stubs` is gone, with its `--watch` and `--check`
  commands and the setuptools command `harnessed.stubs.build.BuildPy`. Type
  checkers read the `type` of an `@event` class as `str`; class patterns still
  narrow events.

### Changed

- Reserved summaries [preserve application tool definitions](docs/guides/tools.md#prompt-caching)
  and append the final instruction to the request. The runtime skips any
  tool calls the model returns during this step.
- Built-in event classes are imported from `harnessed.events` under their class
  names, such as `UserMessageEvent` and `ToolCallFinishedEvent`. The domain
  namespaces `Message`, `Tool`, `Turn` and the others are gone; nine of them
  shared a name with an SDK type and needed an alias.
- A plugin no longer exposes its `emits` classes as attributes such as
  `Training.ProgressEvent`. Consumers import the classes from their module. One
  plugin can list two classes with the same name when their tags differ.
- A compaction summary is marked by `HistoryEntry.summary` (also on
  `StoredMessage`) instead of the message ID prefix `compaction:`. A message
  whose ID merely looks like a summary's stays an ordinary message, and
  `SessionState` holds at most one summary, as a system message. Only `system`
  remains reserved as a message ID; `mount-context:` is no longer reserved.
- Stored messages have consecutive positions starting at zero. Turn, step and
  compaction boundaries count the messages before them.
- A checkpoint stores each step as an object with named fields, such as
  `{"start": 0, "boundary": 5}`, so a field added later keeps the turns readable.
- Opening a session whose store returns two messages at one position raises
  `SessionFormatError` instead of keeping one of them.
- A tool call whose outcome is unknown after a crash has `ToolStatus.UNKNOWN`
  instead of `ToolStatus.CANCELLED` or `ToolStatus.ERROR`. A recorded
  cancellation stays `CANCELLED`, and a call that never started stays `ERROR`
  when the turn is aborted. A call retries only if its tool allowed it both when
  the call started and now.
- A stored `SessionValue` that no longer matches its declared type reads as
  the default and logs a warning instead of raising `ValueError`. The next
  write replaces it.
- A tool's description comes only from `@tool(description=...)`. The docstring
  stays developer documentation and is never sent to the model; a tool declared
  without `description=` has an empty description. `description` is a `str`
  that defaults to `""` on `@tool`, `ToolSpec`, `ToolRegistry.tool()` and
  `ToolRegistry.register()`, and `None` raises `TypeError`. The built-in tools
  keep their wording.
- [State queries](docs/reference/sdk.md#state-records) return records from
  `harnessed.sessions` instead of events, with the same values in a live and a
  reopened session. `session.parent` returns a `ParentLink`, `turn.start` and
  `await turn.start()` return a `TurnStart`, `session.approvals.pending` returns
  `PendingApproval` records, and `session.approvals.grants` and `grant_for()`
  return `ApprovalGrant` records. `session.approvals.records` is removed, and
  `StepBudget.for_step()` takes a `TurnStart`. Hooks, streams and
  `commit.events` still carry the events.
- `Limits(timeout_seconds=...)` bounds the active time of a turn. A paused turn
  spends none of it, and a turn resumed after a restart continues with what is
  left instead of a fresh allowance. The turn records its timeout in
  `TurnLimits.timeout_seconds` when it starts and keeps it if the agent's
  `Limits` change. Each checkpoint stores the time spent in
  `turn.active_seconds`; time between the last commit and a crash is not
  counted.

### Upgrade from 0.37.0

Sessions stored by 0.37.0 or earlier cannot be reopened; opening one raises
`SessionFormatError`. To keep a finished conversation, import the `state` of its
old snapshot under an ID the new store does not hold. Open turns, queued input
and approval grants do not carry over:

```python
state = SessionState.from_dict(old_snapshot["state"])
async with agent.session(id=session_id, state=state, store=store) as session:
    await session.run("Continue where we left off.")
```

A state exported by 0.37.0 marked its summary only by the ID `compaction:<id>`.
`SessionState.from_dict()` and `from_json()` still read such an entry as the
summary when it lacks the `summary` field.

| Area | Action |
| --- | --- |
| [Composition](docs/reference/sdk.md#slots-and-defaults) | Replace `Harness(model, SystemPrompt(text), loop, *plugins)` with `Agent(model=model, instructions=text, loop=loop, plugins=plugins)`. `Agent` always places `Context()`, `TokenEstimates()`, `Approvals()` and `SkillTools()`. `Agent(plugins=...)` takes plugins only; pass a `Model` or `SystemPrompt` as its own argument. |
| [Shared services](docs/reference/sdk.md#share-services-between-sessions) | Replace `Host(Service(Key, value))` and `host.bind(agent)` with `Service(Key, value)` in each agent's `plugins`. Enter resources in the application and close them after their sessions. `SessionRunner`, `AgentBinder` and `HostClosed` are removed, as is `describe().host`. |
| [Host plugins](docs/guides/plugins.md) | List a plugin that observes sessions in each agent. Pass an `Agent` to code that starts work instead of declaring `needs(AgentBinder)`. |
| [Specialists](docs/guides/subagents.md) | List the services a specialist needs in its own agent. It no longer inherits them from the coordinator's host. |
| [Session store](docs/guides/sessions.md#persist-sessions-with-a-store) | In `write`, insert `commit.messages` by session and `position` and replace the stored `commit.checkpoint`. In `read`, return `StoredSession(messages, checkpoint)`. |
| [Domain rows](docs/guides/sessions.md#commit-application-changes-atomically) | Map them from `commit.events` instead of `entry.record` in `commit.journal`. The events carry no sequence; use `message.position` to order messages. |
| [In-memory continuation](docs/guides/sessions.md#continue-from-application-owned-state) | Pass a `SessionState` as `state=`. Replace `session.recovery()` with a store when the open turn must survive, or with `session.state()` when the conversation is enough. |
| [Reopened sessions](docs/guides/sessions.md#resume-after-a-crash) | Call `session.resume()` after opening a stored session. An interrupted turn used to end as `aborted` and queued input used to start on its own; both now wait. Call `session.abort()` to drop them. |
| [Turn inspection](docs/guides/sessions.md#resume-after-a-crash) | After reopening, event buffers and request lookup contain only new activity. For earlier work use `turn.steps`, `step.response` and `turn.completed_tools`. |
| [Paused sessions](docs/guides/sessions.md#resume-after-a-crash) | Use `submit()` to queue input on a paused session. `run()` raises `SessionStateError` there. |
| [Step limits](docs/reference/sdk.md#turn-limits) | Replace `StepLimit(max_steps=n)` with `Agent(limits=Limits(default_steps=n))` to keep a default that a run may raise, or with `Limits(max_steps=n)` for a ceiling. Move `final_step=` along. A per-run `token_budget=` now also reserves the estimated input of each request, as it already did with `Limits`. To detect tool-free requests, check `request.tool_requirement` for `ToolRequirement.no_tool()`. |
| [Readonly tools](docs/guides/tools.md) | Check that every `readonly=True` tool is safe to repeat. Declare `idempotent=True` on writes that are. |
| [Tool status](docs/guides/sessions.md#resume-after-a-crash) | Handle `ToolStatus.UNKNOWN` in exhaustive matches, and reconcile external state for those calls instead of treating them as cancelled. |
| [Message positions](docs/guides/sessions.md#persist-sessions-with-a-store) | Use `state.next_position` in place of `state.next_sequence`. Count stored messages when supplying compaction boundaries. The `SessionAppended` hook no longer exposes `seq`. |
| [Event types](docs/guides/events.md#declare-application-events) | Replace `DurableEvent` with `RecordedEvent` from `harnessed.events` in imports, base classes, hooks and type annotations. Event tags, delivery and storage behavior are unchanged by this rename. |
| [Plugin events](docs/guides/events.md#declare-application-events) | Declare custom events with `emits = (MyEvent,)` on the plugin class. `Plugin.events` no longer registers them. |
| [Stored events](docs/guides/events.md#discriminated-unions-and-json) | Replace `registry.encode(event)` and `decode(record)` with a Pydantic `TypeAdapter` over the event classes you store, and drop the `version` envelope. |
| [Child sessions](docs/guides/sessions.md#persist-sessions-with-a-store) | Read `session_id`, `turn_id` and `call_id` instead of `parent_session_id`, `parent_turn_id` and `parent_call_id` on `session.parent`, `commit.checkpoint.parent` and `SessionState.parent`. Match `SubagentLinkedEvent` only in hooks and streams. |
| [Turn starts](docs/reference/sdk.md#state-records) | Read `output_type`, the output type's key, instead of `output_schema` on `turn.start` and on the value of `await turn.start()`. |
| [Approval queries](docs/reference/sdk.md#state-records) | Read the fields of `session.approvals.pending` and `grants` directly instead of through `request` and `resolution`, for example `grant.scope` and `grant.tool`. Replace `session.approvals.records` with `session.last(ApprovalResolvedEvent)` or an approval hook. |
| [Session values](docs/guides/plugins.md) | A value that no longer matches its schema now reads as the default. Use a new key for a value whose loss matters, such as a spent budget. |
| [Structured output](docs/guides/structured-output.md#output-types-and-conversation-state) | Pass the output type instead of `OutputContract(key, Type)`, also in `restore_outputs`. Keep the type's module and name stable while stored sessions wait for it. |
| [Models](docs/guides/models.md#choose-a-model) | Configure a language model in place of a `typesafe:` model or a PydanticAI `DecisionModel`. Drop the `typesafe` extra and remove `HandOffError` handlers. |
| [Tool parameters](docs/guides/tools.md) | Close a fixed set of values with `Literal[...]` or a `StrEnum`. For a set that follows plugin state, check the value in the tool and raise `ToolError` with the values it accepts. Stop handling `ToolDisabledReason.NO_CHOICES`. |
| [Event classes](docs/reference/events.md) | Import built-in events by class name from `harnessed.events`: `Message.UserEvent` becomes `UserMessageEvent`, `Tool.CallFinishedEvent` becomes `ToolCallFinishedEvent` and `Compaction.AppliedEvent` becomes `CompactionAppliedEvent`. Drop aliases such as `Plugin as PluginEvents`. |
| [Plugin events](docs/guides/events.md#declare-application-events) | Replace `Training.ProgressEvent` with `ProgressEvent` imported from its module, and `Rules.RuleTriggeredEvent` with `RuleTriggeredEvent` from `harnessed.plugins.rules`. Remove `harnessed.stubs.build.BuildPy` from `[tool.setuptools.cmdclass]` and delete the generated `.pyi` files. |
| [Tool descriptions](docs/guides/tools.md) | Move the docstring the model should read into `@tool(description="...")`, also on tools registered with `ToolRegistry.register()`. Replace `description=None` with no argument. |

## 0.37.0 (2026-12-12)

### Highlights

- Inspect active plugins and diagnose unavailable tools with
  [`session.inspection`](docs/guides/plugins.md#inspect-a-live-session).
  Add `Introspection()` to expose four read-only tools to the model.
- Declare [typed plugin events](docs/guides/events.md#declare-application-events)
  with `@event` and `emits`. Generate type stubs with `python -m harnessed.stubs`
  or the setuptools build hook. Existing `events` declarations still work.
- Use [`Approvals.auto`](docs/guides/approvals.md#combine-automatic-review-and-human-confirmation)
  for model review. Require one-off human confirmation with `Decision.HUMAN`,
  set a risk ceiling with `max_risk` or restrict calls with `guard`.
  New user instructions invalidate pending automatic approvals.
- [Subagents](docs/guides/subagents.md#forks-and-follow-up-runs) can start
  from the parent's conversation with `fork=True` and continue with `followup`.
- Ship [skills](docs/guides/skills.md#skills-a-plugin-brings) as package data.
  [MCP](docs/guides/mcp.md) supports server skills and instructions, background
  tasks and application-provided input handlers.
- Experimental installables prepare sandbox
  dependencies on demand or before setup with `Installables(on_mount=True)`.
  [Extensions](docs/guides/extensions.md#what-loading-does) track local imports
  under the extension directory and `source_roots`. Reload after editing a helper.
  Reopening a session loads the current files without another approval.
- Test custom loops offline with [`LoopContract`](docs/guides/testing.md#test-a-custom-loop).
- Fixed a preview storage warning that could exceed the minimum output limit.

### Upgrade from 0.36.0

Upgrade session and audit readers before writers. Existing sessions open
directly. Keep a pre-upgrade copy for rollback. New writes use conversation
state **6**, snapshot **3**, journal entry **4**, recovery **9** and audit
envelope **12**. See [document formats](docs/guides/sessions.md#stored-documents).

| Area | Action |
| --- | --- |
| [Events](docs/reference/events.md) | Import domains from `harnessed.events` and qualify classes in hooks, annotations and patterns. For example, use `Text.DeltaEvent` for `TextDeltaEvent`, `Message.UserEvent` for `UserMessageEvent` and `Observation.IncludedEvent` for `ObservationsIncludedEvent`. Tags stay the same. `TurnResultEvent` stays in `harnessed.events.stream`. |
| [Approvals](docs/guides/approvals.md#respond-to-a-request) | Reauthorize remembered actions. Grants match exact arguments and execution context unless `grant_key` groups arguments. Register responder services explicitly if plugins depend on them. Use `Session.approvals` to answer, inspect or revoke requests. Tool and session contexts expose only `ApprovalRequests`. |
| [User input](docs/guides/approvals.md#user-instructions-and-steering) | Mark human input passed as `UserMessage` with `origin=InputOrigin.USER` from `harnessed.models`. Bare messages default to application data. Prior checkpoints supply no verified user instructions. |
| [Child runs](docs/guides/subagents.md#forks-and-follow-up-runs) | Parse new `delegate` results like `wait` results. Read `child_id` and `run_id` and drop the `type` check. Saved results keep their original JSON. Audit events keep `child_session_id`. Existing receipts reopen as the first run. Authorize `SubagentAction.FOLLOWUP` separately and pass its `run_id` to `wait`. |
| [Child factories](docs/guides/subagents.md#custom-session-factories) | Yield a `ChildRuntime` such as `Session`. Honor `request.state` for forks and reopen the same child on `request.resume`. |
| [Tool output](docs/guides/output.md) | Replace `Spill` with `ToolOutputPreview` from `harnessed.plugins`. Change prompts, calls and policies from `read_spill` to `read_tool_output`. Retained paths, offsets and limits still work. |
| [Skills](docs/guides/skills.md) | Wrap folder paths in `Plugin.skills()` with `Skill.scan()`. Use `Skill.from_dir()` for one skill. Replace `SkillDirectory.path` with `root` and `SkillEntry.directory` or `inline` with `source`. A server can supply a `SkillReader`. Archived skills have no filesystem directory. |
| [Shell](docs/guides/background-shell.md) | Combine `Shell()` and `BackgroundShell(timeout_seconds=300)` as `Shell(background=True, background_timeout_seconds=300)`. Use `Shell.start_command` in policies. Both modes share `cwd` and expose `run_command`. Background mode requires an interactive backend at startup. |
| [Plugin configuration](docs/guides/plugins.md#typed-configuration-without-duplicate-declarations) | Check defaults and factory results against field constraints. `PluginConfig` validates omitted fields. |
| [MCP](docs/guides/mcp.md) | Refresh the `harnessed[mcp]` extra for `fastmcp-tasks`. Importing the integration enables task support for FastMCP clients created later in the process. |

#### Import and attribute changes

| 0.36.0 | 0.37.0 |
| --- | --- |
| `WorkspaceBackends` in `harnessed.plugins` | `CustomWorkspace` in `harnessed.plugins` |
| `SandboxBackend.file_system`, `SandboxServices.file_system` | `filesystem` |
| `FileSystemBackend`, `LocalFileSystem` in `harnessed.plugins.filesystem` | `FilesystemBackend`, `LocalFilesystem` in `harnessed.filesystem` |
| `FileStat`, `SearchResult`, `search_files` in `harnessed.plugins.filesystem` | `harnessed.filesystem` |
| Shell backends, `LocalShell`, `ProcResult`, `ShellProcess`, `ProcessSnapshot`, `ProcessState` in `harnessed.plugins.shell` | `harnessed.shell` |
| `BackgroundShellConfig` | `ShellConfig` in `harnessed.plugins.shell` |
| `EnvelopePosition`, `InvalidEnvelope` in `harnessed.plugins` | `harnessed.tools` |
| `harnessed.runtime.plugin` | `harnessed.plugin` internally, `harnessed` for plugin authors |
| `harnessed.runtime.hooks` | `harnessed.hooks`, with `SessionAppended` in `harnessed.sessions.hooks` |
| `harnessed.runtime.control`, `.inbox`, `.attachments`, `.buffering` | Corresponding modules under `harnessed.sessions` |
| `harnessed.sessions.approvals`, `.children`, `.control`, `.inbox`, `.requests`, `.turns` | Corresponding modules under `harnessed.sessions.projections` |
| `Approval`, `ApprovalState` in `harnessed.approvals.policy` | `harnessed.sessions.projections.approvals` |
| `harnessed.sessions.publishing` | `harnessed.sessions.hooks` |
| `harnessed.sessions.result` | `harnessed.output.result` |
| `harnessed.tools.workspace` | `harnessed.filesystem`, `harnessed.shell` |

## 0.36.0 (2026-12-11)

### Added

- A session plugin can inject `Turns` from `harnessed` with `needs(Turns)`.
  `await self.turns.submit(...)` wakes an idle session or queues a separate
  turn behind the current one and returns a typed run handle. See
  [submit a turn from a plugin](docs/guides/plugins.md#submit-a-turn-from-a-plugin).
- `ModelRequest.tool_requirement` lets a `PrepareRequest` hook require a tool
  call for one step without changing the request's tools, so the cached prompt
  prefix survives. `ToolRequirement` from `harnessed.models` is `auto()` (the
  default), `any_tool()`, `no_tool()` or `tool(name)`. The PydanticAI adapter
  sends it as the provider's tool choice. When PydanticAI or the provider
  rejects the request because the model cannot force a call, such as Claude
  Opus 5.5 or an older Claude model with extended thinking, the adapter sends
  it again without the requirement and logs a warning. The reserved summary
  step drops the requirement. See
  [require a tool for the next step](docs/guides/tools.md#require-a-tool-for-the-next-step)
  and [#271](https://github.com/mathisarends/harnessed/issues/271).
- `Denial(reason)` from `harnessed.hooks` denies a call from a `ToolPolicy`
  hook and gives the model the reason as the denied tool result.
  `ToolPolicyAppliedEvent.reason` records it. `Decision.DENY` still answers
  `"Denied by policy"`.
- `ScriptedModel` fails a request with the new `ScriptMismatch` from
  `harnessed.testing` when a scripted response breaks the request's tool
  requirement.

### Changed

- **Breaking:** `ToolPolicy` is a `Waterfall[Decision | Denial]`. A handler
  that awaits `next_()` can receive a `Denial` from a later hook.
- The `pricing` extra supports genai-prices 0.3. With that version,
  `live_prices()` fetches data from `genai-prices.pydantic.dev`. See
  [usage and costs](docs/guides/models.md#usage-and-costs).
- OpenTelemetry tracing supports SDK 1.46, which drops new attributes when a
  span reaches its attribute limit. Step and request correlation attributes
  survive with both the previous and current retention policies. See the
  [tracing guide](docs/guides/tracing.md).

### Upgrade from 0.35.0

1. In `ToolPolicy` hooks, change `Next[Decision]` to
   `Next[Decision | Denial]` and widen the return annotation if the hook
   forwards the downstream result. Import `Denial` from `harnessed.hooks`
   and handle it before interpreting the result as a `Decision`. Returning
   `Decision.DENY` still gives the model the generic denial message. See
   [denial reasons](docs/guides/tools.md#denial-reasons).
2. Custom model adapters can map `ModelRequest.tool_requirement` to the
   provider's tool choice while sending the full tool catalog. When a provider
   cannot force a call, enforce required ordering with `ToolPolicy`. Update
   `ScriptedModel` fixtures to satisfy any requirement set by a hook or the
   request fails with `ScriptMismatch`. See
   [require a tool for the next step](docs/guides/tools.md#require-a-tool-for-the-next-step).
3. Upgrade session and audit readers before writers. Existing sessions and
   audit events open directly. Earlier requests default to
   `ToolRequirement.auto()` and policy events to `reason=None`. New writes
   use recovery format **8**, journal entry format **3**, and audit envelope
   version **11**. Retain pre-upgrade data for rollback to 0.35.0. See
   [read compatibility](docs/guides/sessions.md#stored-documents).
4. If you allowlist hosts for live pricing and use genai-prices 0.3, allow
   `genai-prices.pydantic.dev` or configure your own price source. See
   [usage and costs](docs/guides/models.md#usage-and-costs).

## 0.35.0 (2026-12-08)

### Added

- A decision model fills the model slot. `Agent(model="typesafe:jev-latest")`
  and any PydanticAI `DecisionModel` answer a step by picking a tool with
  closed arguments or the turn's output type. The model receives the system
  prompt as instructions. Install the new `harnessed[typesafe]` extra for
  TypeSafe models. See [decision models](https://github.com/mathisarends/harnessed/blob/v0.35.0/docs/guides/models.md#decision-models).
- `HandOffError` reports a step that a decision model left to another model,
  with the picked `route` and its `probability`.
- `ToolParameter(choices=...)` closes a `str` tool parameter to a set of values.
  It takes a sequence of values, a mapping from each value to its description,
  or a plugin method that returns either from the current state. Each model
  request carries the current set, and a call with another value is refused
  before the approval policy and before the tool runs. A decision model can fill
  such a parameter. See [parameter choices](https://github.com/mathisarends/harnessed/blob/v0.35.0/docs/guides/tools.md#parameter-choices).
- `Pricing` from `harnessed.integrations.pricing` sets the cost of model usage
  that has none, such as from a custom `Model`, using genai-prices.
  `live_prices()` refreshes the price data hourly in the background while it is
  open. Install the new `harnessed[pricing]` extra. Custom price sources plug
  into the new `PriceUsage` hook. See
  [usage and costs](docs/guides/models.md#usage-and-costs) and
  [#255](https://github.com/mathisarends/harnessed/issues/255).
- `ModelUsageRecordedEvent.model` names the model of each recorded request,
  including compaction. `Summary` and `SummaryError` take an optional `model`.
- `ModelUsage.cache_write_1h_tokens` keeps Anthropic's one-hour cache writes,
  which are billed higher, apart within `cache_write_tokens`. Tracing exports it
  as `harnessed.usage.cache_write_1h_tokens`.
- `ToolRegistry.register_external(reachable=...)` lets an integration hide its
  tools while their source is gone. MCP uses it for a closed connection.

### Changed

- **Breaking change.** `Plugin.instructions()` now returns text, an `Instructions`
  value, or a tuple of those. `SystemPrompt` is the application document and
  sets the format for all sections. See
  [plugin instructions](docs/guides/context.md#declare-one-instruction-block-per-plugin).
- A model that writes no text raises `ConfigError` for a request without an
  output type, before the request is sent.
- **Breaking:** `@tool(when=...)` replaces `@tool(enabled=...)` and
  `ToolParameter(when=...)` replaces `ToolParameter(enabled=...)`. Both take a
  synchronous predicate, not a bool, and evaluate it once per activation. A
  tool's condition no longer runs before every model request, so the tool
  catalog stays stable between steps. `ToolRegistry.register()` and
  `ToolRegistry.tool()` take `when=` as well. See
  [conditional tools](docs/guides/tools.md#conditional-tools).
- **Breaking:** `MCP`, `MCP.stdio()` and `MCP.http()` no longer accept
  `enabled=`. Tools of a closed MCP connection are still hidden.
- `load_skill` and `read_skill_file` are offered in every request of a session
  with `SkillTools`, including every `Agent`, even while no plugin brings
  skills. A runtime mount that adds skills no longer changes the tool catalog.
  Without skills, a call returns an error that no skills are available.

### Upgrade from 0.34.1

1. Replace `@tool(enabled=predicate)` and `ToolParameter(enabled=predicate)`
   with `when=predicate`. A condition that must react to state changing during
   a session belongs in the tool body: raise `ToolError` with what the model
   should do first. Declare `needs` or `observes` for a service the condition
   reads, so that a restart evaluates it again. See
   [conditional tools](docs/guides/tools.md#conditional-tools).
2. Remove `enabled=True`. Replace `enabled=False` by leaving the tool or
   parameter undeclared, or by a `when=` method that reads the plugin's
   configuration.
3. Leave an `MCP` server you do not want out of the plugin list instead of
   passing `enabled=`.
4. Tests that compare a request's complete tool list or token count now also
   see the two skill tools of `SkillTools`.
5. In `Plugin.instructions()`, replace `SystemPrompt(text)` with `text`,
   `SystemPrompt(section)` with the `Instructions` value, and
   `SystemPrompt(first, second)` with `(first, second)`. Flatten nested
   documents into that tuple and leave out absent sections. Return `()`
   for an empty contribution. Choose a format on the application's
   `SystemPrompt` in `Agent(instructions=...)` or `Harness(...)`.
6. Sessions and audit events written by 0.34.1 open directly. Upgrade readers
   before writers and keep pre-upgrade data for rollback. Conversation state,
   snapshots, journal entries, full recovery documents and audit envelopes use
   new versions to account for model attribution and one-hour cache usage. See
   [read compatibility](docs/guides/sessions.md#stored-documents).

## 0.34.1 (2026-12-05)

### Fixed

- Expected tool rejections now log at `INFO` and timeouts at `WARNING`, both
  without tracebacks. Unexpected exceptions still log at `ERROR` with a
  traceback. Tool results stay the same. See
  [#248](https://github.com/mathisarends/harnessed/issues/248).

## 0.34.0 (2026-12-05)

### Added

- `StepLimit` sets a turn's step budget and optional final summary. The
  `BeforeNextStep` hook lets a plugin end a turn before another model call.
- Assistant messages preserve individual text parts. OpenAI Responses can
  label them as progress or answers. `TextDeltaEvent.text_part` identifies
  each part, and `RunResult.text` and native structured output use the answer
  projection. See [assistant text](docs/guides/models.md#assistant-text-in-streams-and-results).
- `Plugin.instructions()` accepts a string as one untitled section.
  `SystemPrompt` still supports titled sections and prompt formats.

### Changed

- **Breaking:** `ReActLoop` replaces `AgentLoop`. `Agent` has no default
  step limit. Custom loops and step hooks use the new budget contract below.
- **Breaking:** Removed `Plugin.with_tool()`, `Plugin.tool_override()`,
  `harnessed.tools.Param` and `harnessed.tools.ToolOverride`.

### Fixed

- Retained skill instructions appear after system messages and before the
  conversation, so the latest user input or tool result keeps its place at
  the end of the dialogue. See [retained skills](docs/guides/skills.md#inspect-and-retain).

### Upgrade from 0.33.0

1. Import `ReActLoop` and `StepLimit` from `harnessed`. Keep settings such as
   `tool_timeout_seconds` and `max_parallel_tools` on `ReActLoop`. Move
   `max_steps` and `final_step` to a `StepLimit` in the plugin list.
   Add `StepLimit(max_steps=32)` to retain the old default. A `max_steps=`
   passed to `run()` still overrides the plugin's limit for that turn. See
   [step limits and summaries](docs/guides/sessions.md#step-progress-and-a-reserved-summary).
2. In custom loops, call `await turn.start()` without arguments and stop
   when `await turn.step()` returns `None`. Resuming a turn uses its recorded
   limits. Replace `TurnProgress` and `event.progress` in step hooks with
   `event.step` and `event.budget`. Check for `None` before reading the budget.
   Import `StepBudget` from `harnessed.hooks` if you need to annotate it.
   See [custom loops](docs/reference/sdk.md#loop).
3. Replace `with_tool()` overrides with descriptions, defaults and bounds on
   the declared `@tool` method. For settings callers can choose, expose them
   through the plugin's `PluginConfig` and use `parameter_fields` for
   configuration-dependent field metadata. To customize a third-party plugin
   without a configuration option, subclass it and redeclare the tool. See
   [tool declarations](docs/guides/tools.md).
4. Replace string operations on `AssistantMessage.content` with `message.text`
   for a transcript or `message.answer_text` for the answer. Code that needs
   part boundaries can handle the tuple of `AssistantTextPart` values directly
   or group streamed deltas by `message_id` and `text_part.index` when a part
   is present. See [assistant text](docs/guides/models.md#assistant-text-in-streams-and-results).
5. Reopen existing sessions and audit logs directly. Upgrade readers before
   writers in a staged rollout because 0.33.0 rejects multipart assistant
   messages. Keep a pre-upgrade copy for rollback. See the
   [session format table](docs/guides/sessions.md#stored-documents).

## 0.33.0 (2026-12-04)

### Added

- `Host` owns shared plugin resources across sessions. Bind an `Agent` or
  `Harness` with `host.bind(definition)` and use the returned `SessionRunner`
  for `run()`, `session()` and `child_session()`. Each session has its own
  plugin activations, tools and history and can override services inherited
  from the host. The host drains its sessions before releasing shared resources.
- Host plugins can use `needs(AgentBinder)` to bind definitions during setup.
  `host.describe()` and `runner.describe().host` show the host declarations.

### Upgrade from 0.32.1

- Continue to use standalone `Agent.run()` or `Agent.session()` as before.
  To share a resource such as a connection pool, move its provider into
  `async with Host(...) as host` and open sessions through `host.bind(agent)`
  while the host is running.
- In a hosted session, `Subagents` automatically binds configured `Agent` and
  `Harness` definitions that use the default `child_session()` implementation.
  Explicit runners and custom factories keep their own session-opening behavior.
  See the [subagents guide](docs/guides/subagents.md#configure-specialists).
- Existing session and audit data from 0.32.1 requires no conversion. Reopen a
  saved session through the same `state=` or `id=` and `store=` arguments on
  either the definition or its bound runner. See the
  [session format table](docs/guides/sessions.md#stored-documents).

## 0.32.1 (2026-12-03)

### Added

- Python 3.15 support on Linux, Windows and macOS.

## 0.32.0 (2026-12-02)

### Added

- `ToolSearch` from `harnessed.plugins` lets the model discover tool schemas on
  demand. Mark tools with `@tool(deferred=True)` or `MCP(..., deferred=True)`.
  Results from `search_tools` reveal matching tools from the next step on.
  The PydanticAI adapter records reveals in provider history on Anthropic and
  supported OpenAI Responses models, keeping `tools` stable. Other providers
  receive each newly revealed schema in `tools`. Compaction resets the reveals
  it summarizes. The default search ranks each query with BM25 over tool names,
  descriptions and parameters. Pass `ToolSearch(search=...)` to override it. See
  [tool search](docs/guides/tool-search.md).
- `ToolDefinition.deferred`, `ToolDefinition.kind` with `ToolKind`,
  `ToolResult.revealed_tools`, `ToolMessage.revealed_tools`,
  `ModelRequest.revealed_tools` and `ModelRequest.tool_search` describe tool
  search to custom `Model` implementations.

### Changed

- Experimental `Extensions.list_extensions()` includes an absolute `path` for
  each source file. Use `path` with file tools and keep passing `name` to
  `load_extension()`. See the [extensions guide](docs/guides/extensions.md).
- The README now links to the [documentation index](docs/index.md) for SDK guides
  and examples.

### Fixed

- OpenAI Responses receives a matching tool search output when a search fails
  or is denied, so the model can continue with no tools revealed by that result.

### Upgrade from 0.31.0

- Existing persisted sessions open with 0.32.0 without a migration. Older tool
  results and messages default to an empty `revealed_tools`. Older tool
  definitions default to `deferred=False` and `kind=ToolKind.FUNCTION`.
- Upgrade all session and audit readers before writers in a staged rollout.
  0.31.0 rejects the new fields in tool results, messages and recorded tool
  definitions, including default values written when tool search is unused.
  Keep a pre-upgrade copy of persisted data available for rollback. See the
  [session format table](docs/guides/sessions.md#stored-documents).
- Consumers that validate the experimental `list_extensions()` response
  against a fixed schema should accept the new string field `path`.

## 0.31.0 (2026-11-29)

### Added

- `Harness(*plugins)` opens sessions from an explicit plugin list and mounts
  nothing else. A `Model` and a `SystemPrompt` are listed as they are. `Agent`
  is now a shorthand over it that places one plugin per argument, and it uses
  public names only.
- `Loop` is the contract of the `loop` slot. A subclass implements
  `run_turn(turn)` and drives the turn through `ActiveTurn`: `start()`, `step()`,
  `may_stop()` and `end()`. `StepSettings` configures tool execution and output
  retries of its steps. `AgentLoop` is written against the same contract. See
  [writing a loop](docs/guides/plugins.md#write-your-own-loop).
- `session.mount(loop)` replaces the loop for the following turns until it is
  unmounted.
- `ContextStrategy` is the contract of the `context` slot, with the operations
  `prepare()`, `recover()` and `compact()`. `Context` implements it with history
  compaction. A `Harness` without a strategy sends requests as they are and
  compacts nothing. See
  [replacing the context strategy](docs/guides/compaction.md#replace-the-context-strategy).
- `Compaction.with_llm(model)` returns a copy that summarizes with another model.
- `SkillTools` is exported from `harnessed` and fills the `skill_tools` slot. A
  `Harness` lists it next to the plugins that bring skills. See
  [discovery and loading](docs/guides/skills.md#discovery-and-loading).
- `TokenEstimates` is the plugin that provides the default token counter. A
  `Harness` lists it for `Context`, `Spill`, `Rules` and other plugins that need
  a `TokenCounter`, or lists `Service(TokenCounter, counter)` instead.
- `agent.describe().fixed` names the services mounted before the listed plugins:
  the tool registry and the system prompt store.
- `session.mount(Approvals(...))` replaces the approval policy until it is
  unmounted. Approval requests that are already waiting keep their settings.

### Changed

- **Breaking:** `Approvals`, `Context` and `AgentLoop` are plugins in the
  `approvals`, `context` and `loop` slots. The model fills the `model` slot and
  the instructions fill the `prompt` slot. `agent.plugins` and
  `agent.describe()` now start with the plugins placed for `model=`, `context=`,
  `instructions=`, `approvals=` and `loop=`, together with `TokenEstimates()` and
  `SkillTools()`.
  `CompositionDescription.loop` is typed as `str | None`.
- **Breaking:** `Context` is no longer a dataclass. Its arguments are
  keyword-only, and `dataclasses.replace()` no longer applies to it.
- **Breaking:** listing a second `Approvals`, `Context` or `AgentLoop` in
  `plugins=` raises `PluginConflict` instead of `TypeError`.
- **Breaking:** `Plugin.without_skills()`, `Plugin.without_tools()`,
  `Plugin.without_instructions()` and `Plugin.with_instructions()` have been
  removed, along with the `ToolAvailability.EXCLUDED` state.
- `Agent(plugins=[Service(Model, model)])` selects the model. Passing `model=` as
  well raises `PluginConflict`.
- The skill tools and the token counter are no longer mounted outside the plugin
  list. `Agent` lists `SkillTools()` and `TokenEstimates()`, so listing a second
  `SkillTools` raises `PluginConflict`. `Context` declares that it needs a
  `TokenCounter`.
- Import `SkillTools` from `harnessed`.
- A `Harness` without `SkillTools()` checks the discovered skills when opening a
  session. An empty catalog needs no loader, including when a mounted plugin's
  folder contains no skills.
- `Agent(loop=...)` accepts any `Loop`, and `agent.loop` is typed as `Loop`.
- `Agent(context=...)` accepts any `ContextStrategy`, and `agent.context` is
  typed as `ContextStrategy`.
- When compaction cannot shorten the history after a provider context overflow,
  the failed request records `ModelAttemptOutcome.EXHAUSTED` instead of `FAILED`.
- A `Context` mounted with `session.mount()` now also applies its tool output
  limit, from the next tool call until it is unmounted.
- `Compaction(llm="provider:model")` is resolved when the agent is built instead
  of when a session opens. One summarization model instance serves every session
  of that agent, like the main model.

### Fixed

- When a custom loop rejects its input before a model step, the session removes
  that input and records the turn end in the same commit. Other queued inputs
  remain available and reopening the session does not replay the rejected input.
- Resolving a named summarization model preserves custom `Context` subclasses.

### Upgrade from 0.30.0

Code that reads `agent.plugins` or `agent.describe().plugins` now also sees the
plugins `Agent` places for its other arguments. Keep your own list if you need
to reuse only the recipes supplied through `plugins=`. Pass `Approvals`, `Context`
and `Loop` implementations through `approvals=`, `context=` and `loop=`.
Use `Harness` for an explicit list with different defaults.

Construct `Context(...)` with keyword arguments and build a new instance to change
its settings. Code that reads concrete built-in settings can keep the
`AgentLoop` or `Context` object it passed to `Agent`. Import `SkillTools` from
`harnessed` for tool selectors. `Agent` already includes the plugin.

| Previous recipe method | Replacement |
| --- | --- |
| `without_skills(...)` | Select a plugin that provides the desired skills, or configure the sources returned by `skills()`. |
| `without_tools(...)` | Select plugins with the tools you need. Authors can move independently selectable tools into separate plugins. Handle `ToolAvailability.NOT_REGISTERED` for tools with no active registration. |
| `with_instructions(...)` and `without_instructions()` | Use plugin configuration or select a plugin with the desired guidance. Return an empty `SystemPrompt()` from `instructions()` to omit a block. |

Put application-wide guidance in `Agent(instructions=...)` or list a
`SystemPrompt` in `Harness(...)`. When constructing a `Harness`, use an explicit
model object for `Compaction(llm=...)`.

Sessions saved by 0.30.0 open directly. See
[read compatibility](docs/guides/sessions.md#stored-documents)
when upgrading from an older storage format.

## 0.30.0 (2026-11-29)

### Added

- `harnessed.experimental` holds features outside the compatibility policy. Its
  names may change or be removed in any release.
- `Extensions(directory)` in `harnessed.experimental` lets an agent write a plugin
  file, load it into its running session, replace it and unload it again. The
  session remembers loaded extensions and restores them when it is reopened.
  `list_extensions` returns each file with the first line of its module docstring,
  so a new session can choose among files earlier sessions wrote. Extension code
  runs in the application's process; `ExtensionAction` provides approval keys.
  See the [extensions guide](docs/guides/extensions.md).
- Plugins can bring their own skills. Override `Plugin.skills()` next to
  `instructions()` and return `Skill` values, `Skill.from_dir(...)` or absolute
  folder paths. `plugin.without_skills(*names)` excludes the named skills, or all
  of them. Skills follow their plugin: a runtime mount adds them and an unmount
  removes them. See the [skills guide](docs/guides/skills.md).
- `SkillEntry.plugin` names the plugin contributing a skill.
- Plugins can declare their own MCP servers with `Plugin.mcp_servers()`. Each
  activation owns the connections and remote tools. See the
  [MCP guide](docs/guides/mcp.md#bring-servers-with-a-plugin).

### Changed

- Importing `harnessed.kernel` now initializes the SDK and loads Pydantic.
  The SDK root resolves its exports during import.
- **Breaking:** a plugin mounted with `session.mount(plugin)` now adds its
  instructions to the system prompt, like a plugin listed when building the
  agent, and removes them when it is unmounted. Previously they were appended to
  each model request as a user message. A change in effective system text is
  recorded as a `SystemMessageEvent` when the next step starts.
- **Breaking:** `SectionDelivery` and the `section_delivery=` argument of
  `session.mount()` have been removed.
- **Breaking:** `Skill` moved to `harnessed`, and `SkillCatalog`, `SkillEntry`,
  `SkillInfo` and `LoadedSkill` moved to `harnessed.skills`.
- **Breaking:** the session registers `load_skill` and `read_skill_file` at startup
  and offers both tools while the live `SkillCatalog` contains skills. Their
  selectors moved from `Skills` to `SkillTools` in `harnessed.skills.tools`.
  Policies can reference them before skills are mounted.
- **Breaking:** `skills` and `mcp_servers` are reserved method names on `Plugin` classes.
- `Skills` no longer claims a slot, so an agent can list several. Plugins that
  contribute the same skill name raise `PluginConflict`; within one plugin earlier
  sources still win.
- The catalog of all listed plugins is one section after the plugin instructions.
  `without_instructions()` and `with_instructions()` on `Skills` no longer change it.
- Loaded skill instructions are added to requests only while a plugin contributes
  that skill. Relative `Skills` folders resolve when the agent is built.

### Upgrade from 0.29.1

Remove `section_delivery=` from `session.mount()` calls and the `SectionDelivery`
import. Replace `SectionDelivery.IGNORE` with
`session.mount(plugin.without_instructions())`. Guidance that must stay out of
the system prompt belongs in a `PrepareRequest` hook of the plugin.

Import `Skill` from `harnessed` and the other skill types from `harnessed.skills`.
Replace `Skills.load_skill` and `Skills.read_skill_file` selectors with those of
`harnessed.skills.tools.SkillTools`. Tool policies can block calls to
`read_skill_file` while it remains visible. Remove any per-recipe skill tool
overrides or exclusions and rename custom tools using the two reserved names.
Use `without_skills()` where `without_instructions()` hid a `Skills` catalog.
Rename methods and class attributes already called `skills` or `mcp_servers` on
your `Plugin` classes. For a renamed tool, use `@tool(name=...)` to preserve its
model-facing name. Saved sessions need no migration.

## 0.29.1 (2026-11-25)

### Fixed

- `SessionRecovery.from_json()` and `from_dict()` can read full format **5**
  checkpoints written by 0.28.0. They convert the checkpoint into a snapshot
  and journal in memory. A paused turn can be resumed with its recorded tool
  results so completed tools do not run again.
- Session document readers validate version numbers and reject unsupported
  versions, including in nested snapshots, conversation state and journal
  entries. Recovery documents still write format **6**.

### Upgrade from 0.29.0

Update to `0.29.1`. Existing `SessionStore` records and format **6** recovery
documents reopen as before. The SDK still writes conversation state in format
**4**, snapshots and journal entries in format **1**, and standalone audit
envelopes in version **9**.

### Upgrade directly from 0.28.0

The [0.29.0 API changes](#0290-2026-11-25) still apply, including the switch
from `on_commit=` to `store=` and the changes to `SystemPrompt`.
To carry forward saved sessions, use the following paths:

1. For a full format **5** checkpoint, decode it with
   `SessionRecovery.from_json()` or `SessionRecovery.from_dict()`. Open the
   recovery with `agent.session(state=recovery)` and call `session.resume()`
   if the turn was paused.
2. For a format **6** split `SessionExecution` document, load it and its
   matching `SessionState` with 0.28.0. Export a full checkpoint with
   `SessionCheckpoint.from_parts(state, execution).to_json()` before upgrading,
   then decode that checkpoint with 0.29.1.
3. To move either result into a `SessionStore`, write the converted snapshot
   and journal together in one transaction. Reopen by ID with
   `agent.session(id=recovery.session_id, store=store)`.

See the [session format table](docs/guides/sessions.md#stored-documents)
for the supported formats and storage steps.

## 0.29.0 (2026-11-25)

**Before upgrading from 0.28.0**, export idle conversations as
`SessionState`. The new store uses snapshots and a journal. The export
preserves conversation state and drops paused turns, queued inputs and pending
approvals. Follow the [upgrade steps](#upgrade-from-0280).

### Fixed

- Compaction can summarize an imported message history before the first model
  call. The built-in summarizer processes it in blocks when it exceeds the
  summarizer's context window, then replaces it with one validated summary.

### Added

- `session.tools.explain()` accepts a decorated tool method as well as its
  model-facing name. A method bound to a recipe inspects that recipe's tool.

- `agent.session(id=..., store=...)` persists a session through an
  application-owned `SessionStore` with two methods. `read(session_id)` returns
  the stored documents as a `StoredSession(snapshot, journal)`, and
  `write(commit)` stores one `SessionCommit` in one transaction. Opening with an
  ID reopens what the store holds, including a paused or interrupted turn, or
  starts the session fresh. Harnessed decodes the documents, skips entries
  before the snapshot and rejects gaps, invalid documents and documents of
  another session with `SessionFormatError`. Child sessions write through their
  parent's store. See
  [persist sessions with a store](docs/guides/sessions.md#persist-sessions-with-a-store).
- `SessionState.from_messages(messages, *, assets=())` starts a conversation
  from a list or tuple of Harnessed messages, without building a JSON document
  or history entries by hand. It accepts every answered tool call and the bytes
  of referenced images, rejects system messages and unanswered tool calls with a
  `SessionFormatError` that names the violated rule, and works wherever `state=`
  does. See
  [start from a message history](docs/guides/sessions.md#start-from-a-message-history).

### Changed

- `Agent(instructions=SystemPrompt(...))` now includes the configured plugins'
  instructions after the application sections, just like string instructions.
  Replace `SystemPrompt.from_plugins(...)` with `SystemPrompt(...)`. The
  `collects_plugins` field has been removed. Use `plugin.without_instructions()`
  on individual plugins whose guidance you intend to omit.
- Session persistence is a snapshot plus an append-only journal. A
  `SessionSnapshot` is the session at its last rest point: the closed
  conversation state, its controls, queued inputs and approvals. Every durable
  event after it becomes one `JournalEntry` that a store writes once. Reopening
  loads the snapshot and replays the journal through the same projection the
  live session uses. A commit inside a turn now carries only the entries
  recorded since the previous commit, so the bytes written per turn depend on
  that turn, not on the conversation before it. Each retained image and spilled
  text is written once, with the snapshot or with the entry that first stored
  it.

### Breaking changes

- The persistence vocabulary follows the snapshot and journal model. Each name
  now says what the value is:

  | 0.28.0 | Now |
  | --- | --- |
  | `session.snapshot()` | `session.state()` |
  | `session.checkpoint()` | `session.recovery()` |
  | `SessionCheckpoint` | `SessionRecovery` |
  | `CheckpointEntry` | `JournalEvent` |
  | `CheckpointExtension` | `JournalExtension` |
  | `CheckpointRequest` | `JournalRequest` |
  | `CheckpointSeed` | `SnapshotSeed` |
  | module `harnessed.sessions.checkpoint` | `harnessed.sessions.recovery` |

  `session.state()` returns the terminal `SessionState`, matching
  `RunResult.state`. `session.recovery()` returns the `SessionRecovery` a session
  reopens from: its `SessionSnapshot` and the journal after it. The record
  discriminators are `journal.extension` and `journal.request`.
- `agent.session(on_commit=...)` is replaced by `agent.session(store=...)`, and
  `CommitHandler` is removed. A store reopens its sessions by ID, so a
  `SessionRecovery` in `state=` together with `store=` raises `ConfigError`.
  With a store, `state=` accepts only a `SessionState` for an ID the store does
  not hold. `ChildSessionRequest.on_commit` is now `ChildSessionRequest.store`.

  ```python
  # before
  class ConversationCommits:
      async def __call__(self, commit: SessionCommit) -> None:
          await repository.save(commit.session_id, commit.checkpoint.to_dict())
          for change in commit.changes:
              project(change.sequence, change.event)

      async def load(self, session_id: str) -> SessionCheckpoint:
          return SessionCheckpoint.from_dict(await repository.load(session_id))


  async with agent.session(id="voyager", on_commit=commits) as session:
      ...
  state = await commits.load("voyager")
  async with agent.session(state=state, on_commit=commits) as session:
      ...


  # after
  class ConversationStore(SessionStore):
      async def read(self, session_id: str) -> StoredSession | None:
          row = await repository.load(session_id)
          return StoredSession(row.snapshot, row.journal) if row is not None else None

      async def write(self, commit: SessionCommit) -> None:
          async with repository.transaction() as tx:
              for entry in commit.journal:
                  await tx.append_entry(commit.session_id, entry.sequence, entry.to_dict())
                  project(entry.sequence, entry.record)
              if commit.snapshot is not None:
                  await tx.save_snapshot(commit.session_id, commit.snapshot.to_dict())


  async with agent.session(id="voyager", store=store) as session:
      ...
  async with agent.session(id="voyager", store=store) as session:
      ...
  ```

- `SessionCommit` is `SessionCommit(session_id, journal, snapshot=None)`.
  `commit.checkpoint`, `commit.changes` and `commit.state_changed` are removed.
  `commit.journal` replaces `changes`, and `commit.snapshot` is set exactly
  when the old `state_changed` was true.
- `SessionRecovery` is `SessionRecovery(snapshot, journal)` with format **6**.
  The old checkpoint's `offset`, `seed` and `control` moved to the snapshot as
  `sequence`, `seed` and `control`; `session_id`, `state`, `events`, `assets`
  and `files` remain available as properties. `SessionSnapshot` and
  `JournalEntry` are new format **1** documents.
- `SessionExecution`, `ExecutionEntry`, `SessionChange`,
  `checkpoint.execution` and `SessionCheckpoint.from_parts()` are removed. The
  split execution document is replaced by the journal.
- A `SessionChange.event` is now `JournalEntry.record`. A recorded model request
  is a `JournalRequest` in the journal; `recovery.events` still resolves it to
  the complete `ModelRequestedEvent`.
- Format **5** checkpoints and format **6** execution documents cannot be read.
  Harnessed ships no migration for them. Exported conversation state
  (`SessionState`, format **4**) and standalone audit envelopes (version **9**)
  are unchanged.

### Upgrade from 0.28.0

For a direct upgrade to 0.29.1, use the
[checkpoint migration above](#upgrade-directly-from-0280) in place of the
conversation-only export and import in steps 1 and 6.

1. Open every stored session with 0.28.0, let it reach an idle turn boundary,
   and export `checkpoint.state.to_json()`. Paused turns, queued inputs and
   pending approvals do not survive this export.
2. Replace the checkpoint columns with a snapshot row per session and a journal
   table keyed by session and sequence.
3. Turn the `on_commit` handler into a `SessionStore`. In `write`, insert each
   entry of `commit.journal`, ignoring an existing sequence, and upsert
   `commit.snapshot` when it is not `None`, in one transaction. In `read`,
   return the snapshot document and the journal documents in sequence order, or
   `None`.
4. Replace `agent.session(state=await load(id), on_commit=handler)` with
   `agent.session(id=id, store=store)`.
5. Map domain rows from `entry.record` instead of `change.event`, and read a
   child's parent link from `commit.snapshot.state.parent` on the commits that
   carry a snapshot; a session's first commit always does.
6. Import the exported state from step 1 with `agent.session(id=...,
   state=SessionState.from_json(...), store=store)`. The session's first
   durable change stores a new snapshot.
7. Rename `session.snapshot()` to `session.state()`, `session.checkpoint()` to
   `session.recovery()` and the types in the table above.
8. Replace `SystemPrompt.from_plugins(...)` with `SystemPrompt(...)`.
   If an explicit prompt previously suppressed plugin instructions, select
   the individual plugins to omit with `plugin.without_instructions()`.

## 0.28.0 (2026-11-24)

### Added

- `Agent(plugins=...)` expands nested lists and tuples at any depth in the
  supplied order. Pass a list returned by a composition function directly as
  an entry. `agent.plugins` and `agent.describe()` expose the individual plugins,
  and slot and dependency checks apply to each plugin.
  ([#189](https://github.com/mathisarends/harnessed/pull/189))

### Upgrade from 0.27.2

Update to `0.28.0`. Existing flat plugin lists, conversation snapshots,
checkpoints, split execution documents and audit envelopes work as before.
To use the new syntax, replace `plugins=[*file_tools(), tracing]` with
`plugins=[file_tools(), tracing]`.

## 0.27.2 (2026-11-23)

### Fixed

- A session starts processing a submitted input after its commit succeeds,
  even if the caller cancels `submit()` before receiving a handle.
- Sessions reject the message ID `system` and the prefix `mount-context:`
  at admission. These IDs are reserved for agent configuration.

Both fixes are in [#185](https://github.com/mathisarends/harnessed/pull/185).

### Upgrade from 0.27.1

Update to `0.27.2`. Existing conversation snapshots, checkpoints, split
execution documents, and audit envelopes use the same formats. If your
application assigns message IDs, avoid `system` and the `mount-context:` prefix.

## 0.27.1 (2026-11-22)

### Fixed

- `session.approvals.allow()` and `deny()` propagate persistence failures when
  committing an approval decision. ([#182](https://github.com/mathisarends/harnessed/pull/182))
- Plugins observing a declared service start once when its provider depends on
  session services such as `SessionLog` or `SessionContext`.
  ([#183](https://github.com/mathisarends/harnessed/pull/183))
- Idle commits that only change session controls or the inbox reuse their
  conversation snapshot, reducing checkpoint overhead for split persistence.
  ([#184](https://github.com/mathisarends/harnessed/pull/184))

### Upgrade from 0.27.0

Update the package to `0.27.1`. Existing conversation snapshots, full
checkpoints, split execution documents, and standalone audit envelopes can be
read directly.

## 0.27.0 (2026-11-22)

### Added

- The SDK root exports the names a plugin is written with: `PluginScope`,
  `PluginState`, `Instructions`, `ToolError`, `Service`, `FinalStepPolicy`,
  `hook`, `needs`, `observes` and `Inject`, next to `Plugin` and `tool`. A
  plugin module no longer needs `harnessed.kernel`, `harnessed.prompts` and
  `harnessed.tools` for them. The root stays lazy, so importing a kernel name
  from it loads no Pydantic or provider code. The existing homes
  `harnessed.kernel`, `harnessed.prompts` and `harnessed.tools` keep exporting
  their names. See the
  [import homes](docs/reference/sdk.md#plugin-authoring).
- `harnessed.context` exports `CompactionPolicy`, so a plugin that declares
  `observes(CompactionPolicy)` imports it through the package facade.
- `agent.session(commit_timeout_seconds=...)` bounds each `on_commit` delivery.
  An expired delivery cancels the handler and fails the commit with the new
  `CommitTimeout` error, so `abort()` and closing no longer wait for a hung
  handler. Subagent sessions share the parent's deadline. Without a deadline,
  delivery is unchanged. ([#159](https://github.com/mathisarends/harnessed/issues/159))
- `session.plugin(Navigation)` returns the typed activation of a plugin class,
  so an application can read what a plugin collected. Pass the recipe when the
  class is mounted twice. `Scope.active_plugins(kind)` is the kernel operation
  behind it. See
  [read results and usage](docs/guides/sessions.md#read-results-and-usage).
- `async with session.approvals.responder():` keeps approval questions of turns
  without an owning `session.stream()` pending, for example turns started by
  `steer()` or a background subagent's notification. They are announced as
  `ApprovalNeededEvent` on `session.subscribe(transient=True)` and answered with
  `session.approvals.allow()` / `deny()`. A closing stream hands its pending
  questions over to an open responder. Without one, behaviour is unchanged.
  ([#162](https://github.com/mathisarends/harnessed/issues/162))
- An active plugin reads its `PluginScope` as `self.scope`, so tools and hooks
  can look up services and dispatch events without storing the `setup()`
  parameter. It is the object `setup()` receives and stays available through
  owned cleanup. On a recipe or a finished activation it raises `RuntimeError`.
  See the [activation contract](docs/guides/plugins.md#activation-scope-and-lifecycle-contract).
- `SessionCommit.state_changed` says whether the commit's conversation state
  differs from the previous delivered commit. `checkpoint.execution` returns a
  `SessionExecution` without the state, and
  `SessionCheckpoint.from_parts(state, execution)` rebuilds the checkpoint, so a
  store can write the state once per change and only the execution part at
  barriers inside a turn. The execution part stores recorded model requests as
  `CheckpointRequest` values that refer to the state's messages by ID, so its
  size inside a turn no longer grows with the conversation. See
  [store state and execution apart](docs/guides/sessions.md#persist-sessions-with-a-store).
  ([#160](https://github.com/mathisarends/harnessed/issues/160))

### Changed

- An activation belongs to exactly one session, and every hook it receives
  comes from that session. This is now a documented and tested contract, so
  hooks no longer need `event.session.log is self._session.log` checks. The
  built-in plugins and the runtime dropped theirs.

### Fixed

- A turn that fails with an exception now discards the queued runs whose
  handles it reports as failed. Each is recorded as
  `InboxRemovedEvent(reason=DISCARDED)` and reaches `on_commit`, so neither the
  live session nor a reopened checkpoint executes them later. A failed commit
  keeps its queue. ([#157](https://github.com/mathisarends/harnessed/issues/157))
- A plugin that `observes(T)` a service no longer starts twice when the plugin
  declaring `provides=T` comes later in `plugins=`. The provider now starts
  first, so the observer and its dependents run `setup()` once and keep their
  state. A provider that cannot start, or that needs its observer, does not
  hold the observer back. Services published only through `scope.provide()`
  are not declared, so their observers still restart when they appear.
- Reopening an interrupted `SessionState` or `SessionCheckpoint` repairs it
  after the session runtime, its services and every plugin are active, and
  before `SessionOpened`. Plugins that need `SessionLog` or `SessionContext`
  now observe the repair records, such as the aborted `TurnEndedEvent`.
  ([#158](https://github.com/mathisarends/harnessed/issues/158))
- Building session snapshots no longer re-hashes every retained image. A
  stored `AssetValue` is verified once, when it is created or decoded, and
  snapshots reuse it; `SessionState` keeps its structural checks. With 40
  retained 2 MB images, a plain turn's overhead drops from about 970 ms to
  450 ms. Decoding a tampered document still fails.
  ([#161](https://github.com/mathisarends/harnessed/issues/161))
- A parallel tool call waiting for an approval answer no longer holds one of
  the `max_parallel_tools` slots. Calls of the same group that need no approval
  run meanwhile, and every approval question of the group is pending at once.
  ([#163](https://github.com/mathisarends/harnessed/issues/163))
- An `on_commit` handler that writes to or flushes its own session now fails
  the commit with `SessionStateError` instead of deadlocking the session.
  Read-only access, such as `session.checkpoint()`, stays allowed.
  ([#159](https://github.com/mathisarends/harnessed/issues/159))
- Answering an approval that no live responder held now raises
  `ApprovalUnavailable` saying so, instead of "This approval is no longer
  pending". ([#162](https://github.com/mathisarends/harnessed/issues/162))
- Split executions include a digest of their conversation state. Reassembly
  rejects stale snapshots even when they have the same history position.
  ([#172](https://github.com/mathisarends/harnessed/pull/172))
- Split commits preserve changes in JSON value types, such as changing `1` to
  `true`. Checkpoint request references preserve the exact JSON data captured in
  model requests, including tool arguments and provider metadata.
  ([#173](https://github.com/mathisarends/harnessed/pull/173),
  [#174](https://github.com/mathisarends/harnessed/pull/174))

### Breaking changes

- `harnessed.plugins` no longer exports `Service` and `FinalStepPolicy`.
  Import both from `harnessed`:

  ```python
  # before
  from harnessed.plugins import FinalStepPolicy, Service

  # after
  from harnessed import FinalStepPolicy, Service
  ```

- `Plugin.scope` is a read-only property, so a plugin that assigns `self.scope`
  now raises `AttributeError`. Remove the assignment if it stored the `setup()`
  parameter, and rename the attribute if it held something else:

  ```python
  # before
  async def setup(self, scope: PluginScope) -> None:
      self.scope = scope


  # after: self.scope is already bound, so setup() needs no assignment
  async def setup(self, scope: PluginScope) -> None: ...
  ```

### Upgrade from 0.26.0

1. Move `Service` and `FinalStepPolicy` imports from `harnessed.plugins` to
   `harnessed`. Remove assignments that cache the setup scope in `self.scope`
   and rename any unrelated attributes with that name.
2. If a plugin declares `observes(T)` and the provider declares `provides=T`,
   review any setup behavior that relied on the observer starting before the
   service became available. The kernel can now start the declared provider first.
3. Continue opening existing format **4** conversation snapshots and format **5**
   `SessionCheckpoint` documents directly. Standalone audit envelopes remain
   version **9**. To adopt split persistence, write `checkpoint.state` and
   `checkpoint.execution` together when `SessionCommit.state_changed` is true
   or when initializing a store. Later execution-only updates must use the
   matching saved state. The new split `SessionExecution` document uses format
   **6**. See [store state and execution apart](docs/guides/sessions.md#persist-sessions-with-a-store).

## 0.26.0 (2026-11-22)

### Added

- `Plugin.with_tool(...)` overrides a declared tool's description and
  model-facing parameter descriptions, defaults and numeric bounds for one
  recipe. Use `Param` from `harnessed.tools` to configure each parameter. See
  [customize a declared tool](https://github.com/mathisarends/harnessed/blob/v0.26.0/docs/guides/tools.md#customize-a-declared-tool).
- `agent.session(on_commit=...)` delivers each `SessionCommit` to an
  application-owned async handler at durability barriers. Commits carry
  `session_id`, so one handler serves a parent and its subagent sessions.
- `session.checkpoint()` returns the complete `SessionCheckpoint` on demand,
  including a running or paused turn. `agent.session(state=...)` accepts a
  `SessionState` or a `SessionCheckpoint`. Checkpoints carry their
  `session_id`, so reopening one keeps its ID without passing `id=`.
- `SessionState` and `SessionCheckpoint` gain `to_dict()` / `from_dict()` for
  JSON-compatible documents, such as a PostgreSQL `JSONB` column.

### Changed

- Messages, model values, diagnostics, assets, built-in events and session
  values are Pydantic dataclasses that share one strict configuration
  (`harnessed.models.values.VALUE_CONFIG`). Field types and constraints replace
  hand-written `__post_init__` type checks; `__post_init__` remains only for
  cross-field invariants. They stay frozen dataclasses, so `fields()`,
  `dataclasses.replace()` (which now validates) and pattern matching keep working.
- The session record envelope is validated by a `SessionRecord` model.
  `SessionCodec` in `harnessed.events.codec` owns the current record format, and
  `EventRegistry` composes it for session-local catalogs.
- Child-session types are exported from their owning packages instead of
  `harnessed.plugins.subagents`.

### Breaking changes

- Harnessed no longer stores sessions. `SessionStore`, `StoredSession`,
  `JsonSessionStore`, `SessionWriteConflict` and `Agent(store=...)` are removed,
  together with the background writer, its 100 ms coalescing and revisions.
- `agent.session(id=...)` names a new session instead of loading it. Reopen by
  passing the stored checkpoint as `state=`; an `id=` that differs from the
  checkpoint raises `ConfigError`.
- `SessionCheckpoint` gains a required `session_id`, and
  `SessionCommit(checkpoint, changes)` reads `commit.session_id` from it.
- Construction is strict. Pass enum members instead of their string values, and
  tuples instead of lists, for example `StepOutcome.COMPLETED` rather than `"completed"`
  and `ToolResult((TextPart("x"),))` rather than `ToolResult([...])`. JSON
  decoding still accepts the persisted enum values and arrays.
- Invalid constructor arguments caught by Pydantic raise
  `pydantic.ValidationError` (a `ValueError`). Update handlers that previously
  caught `TypeError` for those arguments.
- `encode_event` and `decode_event` are removed. Use `builtin_codec().encode(event)`
  and `builtin_codec().decode(record)` from `harnessed.events.codec` for built-in
  events, or `EventRegistry.encode`/`decode` for catalogs with application
  events. Pydantic terminal results accept any `decode(record)` implementation
  as `context={"events": ...}`.
- Decoding a record with non-string mapping keys or an invalid envelope raises
  `SessionFormatError` instead of `TypeError`.
- `freeze`, `to_dict`, `JSONMapping` and `JSONValue` moved from
  `harnessed.models.messages` to `harnessed.models.values`.
- `ModelCacheMetricsEvent.hit_rate` is a property derived from
  `usage.cache_hit_rate` and is no longer a constructor argument or persisted field.
- Audit envelopes use version **9**. Execution checkpoints use format **5** and
  carry their session ID. Conversation snapshots (`SessionState`) keep format
  **4**. The version **3** JSON-store wrapper belonged to the removed
  `JsonSessionStore`.
- `harnessed.plugins.subagents` no longer re-exports child-session types. Import
  `ChildSessionFactory`, `ChildSessionRequest` and `ChildStatusReporter` from
  `harnessed.children`; `ChildActivity`, `ChildReport`, `ChildReportState` and
  `ChildRuntimeState` from `harnessed.events`; and `ChildSession` from
  `harnessed.sessions`.
- `ToolScheduling(resources=...)`, `RuleTriggeredEvent(actions=...)` and similar
  tuple fields reject lists and strings.

### Upgrade from 0.25.0

1. **Export while running 0.25.0.** Stop admitting new work, resume paused
   sessions and let queued work finish. Back up the old store, then open each
   idle conversation with
   the old `Agent(store=...)` and `agent.session(id=conversation_id)`. Save
   `session.snapshot().to_json()` alongside its conversation ID. A snapshot
   preserves conversation state. For active or paused turn recovery, use the
   original checkpoint and 0.25.0 until the session is idle.
2. **Switch to application-owned storage.** Pass an async `on_commit` handler
   to `agent.session()`. In one transaction, save `commit.checkpoint` under
   `commit.session_id` and apply any application changes from `commit.changes`.
   The same handler receives child commits under their own IDs. Implement
   revision checks in your repository if needed and serialize execution per
   conversation. See [receive commits](docs/guides/sessions.md#persist-sessions-with-a-store).
3. **Import the snapshots.** Read each export with `SessionState.from_json()`
   and pass `id=conversation_id, state=snapshot, on_commit=handler` to
   `agent.session()`. Opening a snapshot does not replay old changes. To seed
   your repository immediately, save `session.checkpoint()` before closing.
   For subsequent opens, load the saved checkpoint with
   `SessionCheckpoint.from_json()` or `from_dict()` and pass
   `state=checkpoint, on_commit=handler`. The checkpoint supplies the ID.
4. **Update constructors and imports.** Pass enum members and tuples to
   typed constructors. Catch `pydantic.ValidationError` or `ValueError` for
   invalid Pydantic values. Update JSON helper and child-session imports as listed
   above.
5. **Update audit readers and writers.** Use `builtin_codec()` or the session's
   `EventRegistry` to read and write version **9** records. Read archived version
   **8** records with 0.25.0. The new runtime has no loader for the old JSON-store
   wrapper or format **4** execution checkpoints.

## 0.25.0 (2026-11-21)

### Added

- `Approvals(reviewer=...)` lets an application review a pending approval before
  handing it to its usual responder. `AutoReview` runs a dedicated model session
  with the pending call and a bounded text transcript. A reviewer can allow or
  deny one request, or hand it off to the configured responder. Review and
  handoff share the approval deadline. Approval resolutions record the response
  source and optional rationale. See [model-backed approvals](docs/guides/approvals.md#review-an-approval-with-a-model).
- `Plugin.without_tools(...)` returns a recipe that omits selected `@tool`
  methods, including inherited methods, before schema construction and
  predicate evaluation. `session.tools.explain(...)` reports `EXCLUDED` when
  an active recipe excluded that name and no active tool supplies it. See
  [upgrade notes for the removal of tool exclusions](#upgrade-from-0300).

### Changed

- Contributor checks use Smelt 0.14.0 and enforce explicit duration units in
  numeric fields, parameters and constants.

### Breaking changes

- Duration options use explicit second units. Rename `timeout`, `max_timeout`,
  `startup_timeout`, `call_timeout`, `tool_timeout` and `default_timeout` to
  their `_seconds` forms in Harnessed calls and configuration. Keep the same
  numeric values. Custom shell backends take `timeout_seconds` in `run` and
  `start`. Model-facing shell and subagent calls use `timeout_seconds`, and
  `read_command` takes `wait_seconds`. Update scripted tool calls accordingly.
- Bundled sandbox workers use protocol version 2 for the renamed duration field.

### Upgrade from 0.24.0

1. Update Harnessed API calls and configuration to use the new duration keys.
   For example, use `AgentLoop(tool_timeout_seconds=...)`,
   `Approvals(timeout_seconds=...)` and `MCP(startup_timeout_seconds=..., call_timeout_seconds=...)`.
2. Update custom shell backends and scripted tool calls. Use `timeout_seconds`
   for shell execution and subagent waits, and `wait_seconds` for `read_command`.
   Deploy both ends of any custom sandbox worker transport together with protocol 2.
3. Update consumers that enumerate approval and tool availability outcomes for
   reviewer sources and `ToolAvailability.EXCLUDED`. Existing conversations and
   checkpoints use format **4**, JSON-store envelopes use version **3**, and
   audit envelopes use version **8**. When rolling out model review, update
   audit readers before producing reviewer events.

## 0.24.0 (2026-11-21)

### Added

- Declare typed conversation values on a plugin with
  `SessionValue(schema, key=..., default=...)` from `harnessed.sessions`. Values
  survive compaction, plugin restarts, snapshots and session stores. Read them
  with `get()` and change them with `await set(value)` or `await update(change)`;
  `update()` serializes concurrent read-modify-write changes. See
  [session values](docs/guides/plugins.md#session-values).
- `ServiceView` in `harnessed.kernel` is the base for class attributes that
  present an injected service as a view. `DependencyField` is now a `ServiceView`
  that returns the service unchanged.
- Plugins observe the opening of a session with `@hook(SessionOpened)` from
  `harnessed.hooks`. The hook runs once per opening, after state restoration and
  plugin validation and before queued work starts, and carries the
  `SessionContext` and a shared `time.monotonic()` reading. See
  [observe the opening of a session](docs/guides/plugins.md#observe-the-opening-of-a-session).
- `session.model_request_count` counts local `ModelRequestedEvent` records across
  turns, including failed and cancelled requests. Provider transport retries
  share one request.
- Plugins measure how full the model context is with `ContextMeter` from
  `harnessed.context`. Declare `meter = needs(ContextMeter)` and call
  `await self.meter.measure(request)` to get the `ContextState` that compaction
  triggers receive: estimated input tokens, the output reserve, turns since the
  last compaction, and the effective window, which is the model window capped by
  `Context(max_tokens=...)` or that cap alone when the model reports none.
  See [measure context occupancy](docs/guides/compaction.md#measure-context-occupancy-in-a-plugin).
- `PreStep` and `PrepareRequest` carry `progress`, a frozen `TurnProgress` from
  `harnessed.hooks` with the turn ID, current step, effective `max_steps` and
  final-step policy. It derives `remaining_steps`, `is_last_step`,
  `is_final_step`, `is_turn_start` and `last_tool_step`, the last step that still
  offers tools. Plugins no longer rebuild step progress from the session log.
  See [step progress](docs/guides/sessions.md#step-progress-and-a-reserved-summary).
- One `ToolSelector` names tools everywhere: an action enum member or a
  decorated `@tool` method, never a plain string, so renaming a tool with
  `@tool(name=...)` cannot silently break a rule. Approvals, hooks and
  `session.tools` accept it:
  - `event.matches(selector)` on `ToolPolicy`, `ExecuteTool` and
    `ReviewToolResult` compares the registration captured for the call.
  - `ToolInfo.matches(selector)` applies the same rule, including in
    `CallEnvelope(select=...)` callbacks.
  - `session.tools.resolve(selector)` returns the model-visible `ToolInfo`, or
    `None` when the tool is missing, disabled or lacks services.
  - `tool_name(method)` returns the model-facing name for static text such as
    plugin instructions.

  `ToolSelector`, `ToolReference` and `tool_name` are exported by
  `harnessed.tools`. See
  [select tools without repeating names](docs/guides/tools.md#select-tools-without-repeating-names).

### Changed

- `harnessed.tracing` is the canonical tracing module; the internal
  `harnessed.runtime.tracing` module was removed. Public imports are unchanged.

### Fixed

- `SessionValue` validates defaults and writes against the persisted JSON
  representation. Invalid writes leave the previous value and event log intact,
  and strict schemas can read values restored from a snapshot.
- Mutable `SessionValue` defaults are isolated between sessions. An update that
  mutates its input and then fails leaves the current value intact.
- Hooks on `PluginValueChangedEvent` can write another session value without
  blocking on the original write.
- Traces no longer export external image URLs that contain a value registered
  with `ContentCapture.redacted(...)`. A text placeholder replaces the image and
  `harnessed.input_messages.image_urls_redacted` counts the replacements; the
  model still receives the original URL.

### Breaking changes

- `PluginInstructionsChangedEvent` (`plugin.instructions.changed`) is replaced
  by `PluginValueChangedEvent` (`plugin.value.changed`) with the fields `key`
  and `value`. The value is any JSON value, not only a string.
- `SessionState.plugin_instructions` is replaced by `SessionState.plugin_values`,
  which maps each key to a frozen JSON value. Removing a value is no longer a
  separate operation; a plugin writes its declared default instead.
- The internal `harnessed.prompts.plugin_instructions` module is removed.
  `Rules` stores its active context facts under `harnessed.rules.context`, and
  `Skills` stores loaded skill instructions under `harnessed.skills.loaded`.
- Conversation snapshots move to format **4** and standalone audit envelopes to
  version **8**.
- Context measurement and compaction, child sessions, approvals and structured
  output moved out of `harnessed.runtime` into `harnessed.context`,
  `harnessed.children`, `harnessed.approvals` and `harnessed.output`.
  The former runtime module paths have been removed.
- Import `TokenCounter`, `ContextMeter` and `ContextState` from `harnessed.context`.
  Custom summarizers import `CompactionContext`, `CompactionPrompt`, `CompactionRequest`,
  `DEFAULT_COMPACTION_PROMPT`, `Summarizer` and `Summary` from
  `harnessed.context.compaction`. `CompactionConfig` now lives in `harnessed.context.config`.
- `PreStep.step`, `max_steps`, `is_final_step`, `remaining_steps`,
  `is_last_step` and `is_turn_start` moved to `PreStep.progress`.
- `PrepareRequest` requires a `progress` argument.
- `ToolSelector` no longer includes `str` and replaces `ApprovalSelector`.
- `PreparedToolCall.callback` was removed; use `plan.tool.matches(selector)`.
- `when(tool=...)` in `Rules` takes tool selectors instead of names. A plain
  string raises `TypeError`, and rules match the registered tool rather than
  its wire name.
- `Session.on(...)` was removed. Applications observe with `session.stream()` or
  `session.subscribe()` and answer approvals with `Approvals(approver=...)`;
  plugins use `@hook(...)`. Integrations that need a raw kernel listener call
  `session.scope.on(Event, callback)`.
- `SessionAppended` is no longer exported by `harnessed.hooks`. Plugins hook
  committed durable events directly: `@hook(TurnEndedEvent)` for one class,
  `@hook(A, B)` for several, or `@hook(DurableEvent)` for every committed event.
  Hooks run only in the session where their plugin is mounted, so guards such as
  `if event.log is not self.session.log` are unnecessary.

### Upgrade from 0.23.0

- Replace `PluginInstructionsChangedEvent` with `PluginValueChangedEvent` and
  read `event.key` and `event.value` instead of `event.name` and `event.value`.
- Replace `state.plugin_instructions` with `state.plugin_values`.
- Plugins that persisted conversation facts through the internal
  `PluginInstructions` service declare a `SessionValue` instead.
- Replace imports of `harnessed.runtime.tracing` with `harnessed.tracing`.
- Replace plugin code that combines `harnessed.runtime.budget.ContextBudget`,
  `harnessed.runtime.tokens.count_request` or `harnessed.runtime.compaction` to
  measure context occupancy with `needs(ContextMeter)`.
- In `PreStep` hooks, replace `event.step`, `event.max_steps`,
  `event.remaining_steps`, `event.is_last_step`, `event.is_final_step` and
  `event.is_turn_start` with the same names on `event.progress`.
- Code that dispatches `PrepareRequest` itself passes a `TurnProgress`.
- Replace `ApprovalSelector` annotations with `ToolSelector`.
- Replace hook checks such as `event.call.name == "run_command"` with
  `event.matches(Shell.run_command)` or an action member such as
  `event.matches(ShellAction.EXECUTE)`.
- Replace `when(tool="bash")` with `when(tool=Shell.run_command)` or an action member;
  pass a list for several tools.
- `harnessed.testing.call()` still accepts a plain name to script what a model
  sends on the wire, including unknown tools.
- Replace `session.on(Event, callback)` with a stream or subscription in
  application code, or with `session.scope.on(Event, callback)` where a kernel
  listener is required.
- Replace `@hook(SessionAppended)` handlers that match `event.event` with hooks
  on the matched event classes, and drop the session/log guard.

Persisted state: execution checkpoints stay at format **4** and JSON store envelopes at
version **3**, but both contain conversation state, so entries written by
`0.23.0` raise `SessionFormatError`. There is no automatic migration. To keep
a conversation, finish its open turn with `0.23.0` and export
`session.snapshot().to_json()`. In the exported JSON, set `version` to `4`
and replace the `plugin_instructions` object with `"plugin_values": {}`.
Active rule context and skills loaded before the last compaction are not
carried over. Import the result with `SessionState.from_json(payload)` into a
fresh store. Switch producers and consumers of audit envelopes together.

### Documentation

- [Observe from a plugin](docs/guides/streaming.md#observe-from-a-plugin)
  describes hooks on committed events and their per-session isolation;
  subagent children are separate sessions.

## 0.23.0 (2026-11-20)

### Added

- Use `Plugin.with_instructions(...)` to replace a plugin's prompt block or
  `Plugin.without_instructions()` to omit it. Both methods return a new recipe of
  the same plugin type and apply when composing an agent or mounting a plugin at
  runtime.
- Use `PrepareCompaction` from `harnessed.hooks` to propose plugin handover
  notes for automatic, recovery or manual compaction. Accepted notes are
  prepended to the saved summary within the token budget.
  `CompactionAppliedEvent.accepted_note_keys` identifies the notes that were
  committed. See [plugin handover notes](docs/guides/compaction.md#add-a-plugin-handover-note).

### Documentation

- The examples form a three-stage learning path in `examples.getting_started`,
  `examples.applications` and `examples.plugin_authoring`.
  Run them as modules, for example `uv run python -m examples.getting_started.01_tool_agent`.
  The previous `05_tools_and_injection` example is split into
  `plugin_authoring.02_tool_context` and `plugin_authoring.08_failure_nudge`.
  Remembered approvals moved to `applications.01_approvals`.

### Upgrade from 0.22.0

- Update commands that run examples to use their new module paths.
- Existing persisted sessions need no migration. Conversation snapshots and
  JSON store envelopes remain at version **3**, execution checkpoints at **4**,
  and standalone audit envelopes at **7**. Older compaction events decode with
  an empty `accepted_note_keys` tuple. Upgrade readers before writers in a staged
  rollout. `0.22.0` rejects the new field in audit events and in checkpoints
  that contain a compaction event in an open turn.

## 0.22.0 (2026-11-20)

### Breaking SDK changes

- Configure the model, instructions, execution loop, approvals and context directly
  on `Agent`. Use `plugins=` for instances of `Plugin`. Share compositions with
  ordinary functions returning lists, and omit disabled features when building the
  list. The SDK rejects `None` entries, nested lists, bundles and setup functions.
  The `@plugin` decorator was removed from both the SDK and the kernel. Move setup
  and cleanup into a `Plugin` subclass. Two plugins claiming one slot raise
  `PluginConflict`. `agent.describe()` lists the model, loop and configured plugins.
- Select a workspace provider and install the tool plugins separately. Replace
  `Filesystem(root=path)` or `Shell(cwd=path)` as local providers with
  `[LocalWorkspace(root=path), Filesystem(), Shell()]`, listing only the desired
  tools. Put local shell `env` and `max_output_bytes` on `LocalWorkspace`.
  With a sandbox use `[sandbox, Filesystem(), Shell()]`. For existing backends
  use `WorkspaceBackends(filesystem=storage, shell=runner)`. The previous
  `implementation=` option, `FilesystemTools`, `ShellTools` and their redundant
  configuration models were removed. Migrate `InMemoryFS` and `FakeShell` to
  `WorkspaceBackends(filesystem=..., shell=...)` in tests. Providers share the
  workspace slot. `BackgroundShell` remains an explicit capability.
- The SDK `Plugin` constructor accepts `name=` and `config=`. Migrate constructor
  `hooks=` and `registrations=` to decorated methods or dynamic registration in
  `setup(scope)`. Replace constructor `needs=` with `field = needs(T)` when the
  plugin uses the service, or a class-level prerequisite when it only gates
  activation. Built-in file and shell tools take model arguments directly and
  bind their backends as fields for each activation.
- `Agent(instructions="...")` prepends text to collected plugin instructions.
  `instructions=SystemPrompt(...)` supplies the whole document.
  `instructions=SystemPrompt.from_plugins(..., format=...)` collects plugin
  sections after the supplied parts. Replace `Agent(prompt=...)` accordingly.
- Supply `approvals=Approvals(...)` on the agent. Omitting approvals or using
  `Approvals()` permits every tool. `allow=[...]` defaults unmatched actions to
  denial, including read-only tools. `allow=[]` denies all. `ask=` or `deny=`
  alone restricts the listed actions. Use `default=Decision.ASK` to ask about
  unmatched actions. Replace `confirm=True` and `ToolApprovalGuard` with application
  rules. `readonly` describes tool behavior and scheduling.
- Publish a semantic `StrEnum` member with `@tool(action=...)` so application
  policy can survive renaming a method or its wire name. Rules accept these keys
  and decorated tool references. Replace string selectors for remote tools with
  the MCP client's `actions=` mapping. Matching uses the scheduled registration.
- Replace `PolicyDecision` with `Decision`. A callback can return `request.allow()`,
  `request.deny()` or `request.allow(remember=True)`. Stream responders call
  `await session.approvals.allow(id, remember=True)` or `deny(id)`.
  Approval audit events store the decision and a separate remember flag.
  Standalone audit envelopes use version 7 and execution checkpoints use version 4.
- Move `AgentLoop(context_window=..., max_tool_output=...)` to
  `Context(max_tokens=..., max_tool_output_chars=...)`. Enable history summaries
  with `Context(compaction=Compaction(at=0.8))`. `fallback_tokens=` supplies the
  trigger for an unknown model window. A `DeferCompaction` hook can request one
  extra ordinary step before an automatic summary.
- Runtime mounts deliver plugin instructions as mount-owned context by default.
  Pass `SectionDelivery.ERROR` to require an explicit choice. Use `async with session.mount(plugin)` in place of `session.use(plugin)`.
  Awaiting `session.mount(plugin)` returns a manually owned handle. Use `session.on(...)` for listeners. Move kernel imports (`Inject`, `PluginState`,
  `hook`) to `harnessed.kernel`, tool metadata to `harnessed.tools`, and prompt
  formatting to `harnessed.prompts`. Use `model=` to select a model.
- The fixed runtime owns the session log, tool registry, prompt renderer and loop.
  The earlier composition refactor removed `PluginPack`, `PluginPackPromptPolicy`,
  `ResolvedPluginPack`, `NoopTracer`, the public `ToolOutputLimit` and `PromptRenderer`
  plugins, and `AgentFactory`.

```python
from enum import StrEnum

from harnessed import Agent, Approvals, Compaction, Context, Plugin, tool


class DocumentAction(StrEnum):
    PUBLISH = "publish"


class Documents(Plugin):
    @tool(action=DocumentAction.PUBLISH)
    def publish_revision(self, title: str) -> str:
        return f"Published {title}"


agent = Agent(
    model=model,
    instructions="Help prepare documents.",
    plugins=[Documents()],
    approvals=Approvals(allow=[DocumentAction.PUBLISH]),
    context=Context(max_tool_output_chars=8_000, compaction=Compaction(at=0.8)),
)
```

### Fixed

- With content capture enabled, OpenTelemetry model spans no longer lose
  correlation metadata such as `harnessed.step` and `harnessed.request_id`
  when re-exported history exceeds the SDK's span attribute limit. Model spans
  export the newest input messages that fit, omit older messages whole, and
  record `harnessed.input_messages.omitted` with `harnessed.input.truncated`.
  `OpenTelemetryTracer`, `OTLPTracing` and `otlp_provider()` accept
  `max_span_attributes`; the default follows `OTEL_SPAN_ATTRIBUTE_COUNT_LIMIT`.

### Upgrade from 0.21.0

1. Update agent composition, imports and plugin declarations as described above.
   For apps that require confirmation, set `approvals=Approvals(default=Decision.ASK)`
   and provide an approver or an answering stream. Add explicit allow rules for
   any actions that should run without confirmation.
2. Before upgrading, back up your JSON session store. Using Harnessed `0.21.0`,
   open each conversation by ID, finish any open turn and export its idle
   conversation with `session.snapshot().to_json()`. Keep the backup and the
   original SDK for access to the old execution history and approval records.
3. Install `harnessed==0.22.0`, keeping any extras you use. Load the export with
   `SessionState.from_json(payload)` and pass it as `state=` when opening the
   conversation by ID with a fresh `JsonSessionStore` root. The next turn writes
   the new checkpoint. Both releases use version 3 for standalone conversation
   snapshots and the outer JSON store envelope. The old store entries contain
   version 3 checkpoints, which raise `SessionFormatError` under `0.22.0`,
   including entries for completed conversations.
4. Keep a `0.21.0` reader for archived version 6 audit envelopes. Switch producers
   and consumers of live audit envelopes together to version 7.

## 0.21.0 (2026-11-19)

### Added

- `OTLPTracing` from `harnessed.integrations.opentelemetry` exports spans over
  OTLP/HTTP. Each session owns its provider and drains pending batches when it
  closes. The plugin reads standard OpenTelemetry settings by default and
  accepts explicit overrides. Content capture is off by default.
- `TurnEndedEvent.usage` exposes the turn's recorded `ModelUsage`, including
  compaction and usage from steps recorded before a resume. The same turn total
  is available in `RunResult.usage`.
- OpenTelemetry step and turn spans report aggregate input, output and total
  tokens under `harnessed.usage.*`, including recorded usage before an
  interruption. Cache tokens, reasoning tokens and provider-reported cost
  appear when every usage record in the aggregate supplies the corresponding
  value. These attributes are available with content capture off.

### Upgrade from 0.20.0

- Update your dependency to `harnessed==0.21.0`, keeping any extras you already
  use. For a pip installation, run
  `python -m pip install --upgrade "harnessed==0.21.0"`. For a uv project,
  update the constraint in `pyproject.toml` and run `uv sync`.
- To enable session-owned tracing, install `harnessed[otel]==0.21.0` alongside
  any existing extras and add `OTLPTracing()` to the agent's plugins.
  Set `OTEL_SERVICE_NAME` and
  `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` to configure the service and collector,
  or pass `service_name=` and `endpoint=` to the plugin. To switch an existing
  agent to session-owned export, replace its `OpenTelemetryTracer(...)` plugin
  with `OTLPTracing(...)`. Keep `OpenTelemetryTracer` when the application
  owns a shared provider. See [tracing setup](docs/guides/tracing.md#trace-an-agent).
- For turn-level usage tracking, read `TurnEndedEvent.usage` in event consumers
  or continue using `RunResult.usage`. Keep using `ModelUsageRecordedEvent` for
  per-call usage and historical totals. Older `turn.ended` audit records omit
  `usage` and decode with empty counters. For billing from traces, sum the model
  and compaction spans to count each call once.
- No storage migration is required. Conversation state, checkpoints and JSON
  stores use format **3**, and standalone audit envelopes use version **6**.
  In a staged rollout, upgrade standalone audit readers before writers.
  The 0.20.0 decoder rejects the new `usage` field in `turn.ended` records.

## 0.20.0 (2026-11-19)

### Added

- Model spans with content capture enabled export OpenInference messages,
  tools and invocation parameters. Phoenix can display text, tool calls and
  images inline. Each distinct image, including a stored session asset, is
  exported once per session. Later occurrences reference the first span.
  `max_image_bytes` caps each image at 5 MiB of decoded data by default.
  See [model messages and images](docs/guides/tracing.md#model-messages-and-images).

### Changed

- The SDK organizes services and implementation modules by domain. The
  `harnessed.services` module and `harnessed.core` package were removed. The event
  registry now takes its built-in live notifications from the event vocabulary
  independently of the UI stream projection.
- Tool schemas and envelope fields use immutable snapshots.
  Plugin activation and dependency tracking use one runtime per scope tree,
  shared by its owners.
- Development checks pin Smelt 0.13.0 and use its package and style policy
  structure. See the [Smelt policy](docs/contributing/smelt.md).

### Upgrade from 0.19.0

| Import from 0.19.0 | Import in 0.20.0 |
| --- | --- |
| `harnessed.services.SessionContext` | `harnessed.sessions.SessionContext` |
| `harnessed.services.SystemPromptStore` | `harnessed.prompts.SystemPromptStore` |
| `SessionTools`, `ToolAvailability`, `ToolExplanation`, `ToolRegistry` from `harnessed.services` | `harnessed.tools` |
| `CompactionContext`, `CompactionRequest`, `Summary`, `Summarizer` from `harnessed.services` | `harnessed.plugins.compaction` |
| `StreamEvent`, `StreamItem`, `TurnResultEvent` from `harnessed.events` | `harnessed.events.stream` |
| `harnessed.events.EventRegistry` | `harnessed.events.registry.EventRegistry` |
| `harnessed.models.PydanticAIModel` | `harnessed.models.pydantic_ai.PydanticAIModel` |

- Replace imports from the former internal `harnessed.core` package with the
  public paths in the [SDK reference](docs/reference/sdk.md). Use
  `EventRegistry.kind(tag)` for class lookup. `builtin_types` is now internal.
- Update model-span consumers to read `llm.input_messages`,
  `llm.output_messages`, `llm.tools`, and `llm.invocation_parameters` in place
  of `input.value`, `output.value`, `request.tools.value`, and
  `request.settings.value`. Model input contains only newly shown messages by
  default. Set `full_input_messages=True` to include the full request on each
  span. `max_content_length` now applies to each message text part and
  tool-argument string on model spans.
- Review any trace content filters. Model and tool content represents images
  as `{"type": "image", "image": "<sha256>"}` and model input filters see the
  messages selected for the span. Remove image stand-ins in the filter to omit
  those images from export.
- Existing conversation state, checkpoints and JSON stores use version **3**.
  Standalone audit envelopes use version **6**. Existing event tags and storage
  formats carry forward from 0.19.0.

## 0.19.0 (2026-11-17)

### Added

- `StreamModel` from `harnessed.hooks` lets plugins wrap or replace the agent
  loop's model stream. Handlers return an async context manager, which the
  runtime enters and closes. See [model stream hooks](docs/guides/models.md#wrap-or-replace-an-agent-model-stream).

- `ToolParameter(enabled=...)` on `Annotated` signature arguments freezes their
  availability per activation. Disabled arguments disappear from inspection and
  model requests and reject explicit input, including the declared default.
  Conditions accept booleans, mounted instance methods and injected services;
  a separate policy service is optional. `params=Model` fields reject the marker.
- `Scope.get(key, default=None)` and `PluginScope.get(key, default=None)` return a
  visible service or the default instead of raising `MissingService`, for
  optional collaborators such as an `Approver` or a `CompactionPolicy`.

### Changed

- Pin the development Smelt CLI to 0.12.0 for local checks, prek and CI. Enforce
  named collection arguments, ownership-aware private access and at most twelve
  private definitions per module. Split PydanticAI into adapter/conversion, MCP
  into plugin/transport, and the sandbox worker into protocol models, filesystem
  and runtime modules. Their package facades preserve existing import paths, and
  Docker/Bubblewrap receive the complete worker as an isolated in-memory source
  bundle. The three packages also enforce constructor and comprehension limits.
  Document the decision for every new rule in the
  [Smelt policy](https://github.com/mathisarends/harnessed/blob/v0.38.0/docs/contributing/smelt.md#review-advisory-findings).
- The `eof` flag of the background shell's `write_command` tool is keyword-only.
  The model-facing tool schema is unchanged.
- Contributor lint policy: Ruff now bounds function complexity and enforces
  simplified expressions, keyword-only boolean flags, used parameters and
  owner-only private access. Long runtime, session, kernel, tool, compaction and
  integration functions were split into named steps without behavior changes.
- Internal `harnessed.core.events`, `harnessed.core.runtime` and
  `harnessed.core.tools` packages re-export their cycle-free members, and the
  library imports those names through the package. Smelt warns when a module
  imports three or more modules of one of these packages instead of its facade.

### Upgrade from 0.18.0

- Direct Python calls of `Shell.write_command` pass `eof=True` by keyword.
- Persisted formats remain at version **3** for conversation state, checkpoints
  and JSON stores, and version **6** for standalone audit envelopes.

## 0.18.0 (2026-11-16)

### Added

- Registry-wide call envelopes. `CallEnvelope(Model, select=..., on_invalid=...,
  position=...)` from `harnessed.plugins` adds an envelope to every selected tool,
  including tools of other plugins, MCP servers and `register_external`, registered
  before or after it, without changing those tools. It builds on the new
  `ToolRegistry.envelope(...)`, which returns a `Disposer` like
  `result_converter`. Each tool's envelope layout is now resolved lazily and cached
  per set of active envelopes; `ToolInfo.envelope` and `event.envelope` report the
  combined set, registry-wide envelopes first.
- `InvalidEnvelope.DROP` (exported with `EnvelopePosition` from
  `harnessed.plugins`) lets a call with missing or invalid envelope fields run
  without the envelope value; it is the default for registry-wide envelopes.
  Per-tool `@tool(envelope=...)` keeps failing the call.
- `EnvelopePosition.LEADING` / `TRAILING` places a registry-wide envelope's fields
  before or after the tool's parameters, for example a rationale before acting and
  an action label summarizing the concrete arguments after them. `LEADING` is the
  default; a tool's own `@tool(envelope=...)` always leads.
- `envelope_value(call, Model)` from `harnessed` reads `Model | None` from a call's
  raw arguments, for event consumers such as UIs that show action labels.
- A registry-wide envelope that conflicts with a Python tool raises `ValueError`
  for whichever of the two mounts second. On external and MCP tools, a conflicting
  registry-wide envelope is skipped for that tool with a logged warning.

### Upgrade from 0.17.0

- No code changes are required. Per-tool `@tool(envelope=...)` declarations keep
  their behavior and still fail calls with missing or invalid envelope fields.
  When adding `CallEnvelope`, expect `ToolInfo.envelope` and `event.envelope` to
  list registry-wide envelopes before a tool's own ones.
- No persistence migration is required: conversation state remains format **3**,
  checkpoints and JSON stores format **3**, and standalone audit envelopes
  version **6**.

## 0.17.0 (2026-11-14)

### Added

- Tool call envelopes: Pydantic models whose fields the model supplies with a call
  but the tool callback never receives. Declare them with `@tool(envelope=(...,))`
  or `ToolSpec(envelope=...)`, including for external tools. Envelope fields lead
  the tool schema, are validated separately and are exposed to `ToolPolicy`,
  `ExecuteTool` and `ReviewToolResult` as `event.envelope: ToolEnvelope`.
  `ToolInfo.envelope` lists the merged models. `ToolCall.arguments` keeps the raw
  arguments. Conflicting field names raise `ValueError` at registration.

### Changed

- Upgrade the locked Smelt CLI to 0.8.0 and adopt its stricter source policy:
  information hiding (including internal data attributes), private-symbol imports,
  package-only `__all__`, keyword-only parameters after the third positional one,
  named tuple records, `StrEnum` discriminators with explicit values, awaited call
  arguments and canonical `.yaml` filenames. `harnessed.core.prompt.system_prompt`
  is now `harnessed.core.prompt.system`; the CI workflow is `tests.yaml` and the
  MkDocs configuration `mkdocs.yaml`. Public SDK import paths are unchanged;
  see the upgrade notes below.
- Split the two largest runtime modules into typed components without changing
  behavior. `SessionLog` delegates its inbox, approval and request indexes,
  observer fan-out and interruption repair planning to dedicated session
  components. `Session` delegates run submissions and live stream fan-out to the
  new `RunSubmissions` and `TurnStreams` components.

### Upgrade from 0.16.0

- Existing tools need no changes unless you opt into `envelope=`. When adopting
  envelopes, include required fields in scripted calls; callbacks still receive
  only tool parameters. Read parsed values through `event.envelope.get(Model)`
  in policy/execution/review hooks. Raw arguments still contain envelope fields.
  See [tool call envelopes](docs/guides/tools.md#tool-call-envelopes).
- Direct calls to the built-in `Rules.review` and `Spill.spill` hooks must pass
  injected services by keyword; ordinary framework dispatch already does this.
- Code importing the implementation helper `harnessed.kernel.di.bind_injected`
  must pass its fourth argument as `kwargs=...`. Prefer the public
  `harnessed.kernel.binding_plan(callback).bind(...)` operation.
- Internal implementation attributes are now private. Use public SDK operations
  instead of accessing runtime internals. For prompt omission diagnostics, use
  `print(agent.prompt)`. Imports from `harnessed.core.prompt.system_prompt` must
  move to the public facade (`SystemPrompt` from `harnessed`).
- Update automation referencing `tests.yml` or `mkdocs.yml` to `tests.yaml` or
  `mkdocs.yaml`. The Trusted Publishing workflow remains `release.yml`; its PyPI
  publisher identity does not change. The obsolete repository `tickets/` folder
  is removed; track work in GitHub issues.

No persistence migration is required from 0.16.0: conversation state remains
format **3**, checkpoints and JSON stores format **3**, and standalone audit
envelopes version **6**. Upgrading from an earlier release still requires the
intervening checklists below; legacy state/audit formats have no automatic
converter. Back up stored data and retain an old application environment if it
must remain readable.

## 0.16.0 (2026-11-10)

This release implements the Compaction API designed in 0.15.1. It changes the
public compaction configuration and persisted conversation formats.

### Added

- Complete summarization prompt replacement through `prompt`, including sync and
  async factories and the public `DEFAULT_COMPACTION_PROMPT`.
- Separate summary model selection through `llm`. Custom `Summarizer`
  implementations accept `CompactionRequest` and return `Summary`; these types
  and `CompactionContext` are exported by `harnessed.services`.
- `keep_last_steps=2` retains complete model/tool steps across turn boundaries,
  including while idle and after snapshot restoration. Task inputs, steering,
  tool-call/result pairs, multimodal content and provider state remain protected.
- Finite budgets derived from context and model limits, optional whole-input
  targets through `target_ratio` or `target_tokens`, and an optional strict
  `max_summary_tokens` text ceiling. At most one further summarization attempt is
  permitted; complete output is never sliced to fit, and all incurred usage is
  recorded. Targets remain best effort and the ordinary context guard still
  applies before provider calls.
- Captured before/after input counts, context window, output reserve and explicit
  target in compaction lifecycle events. Derived occupancy ratios, freed tokens
  and target outcomes remain available after replay or observer failure.
- Updated guides, SDK/event references, offline examples and consumer typing
  contracts for the implemented API.

### Upgrade from 0.15.1

| Previous usage | 0.16.0 replacement |
| --- | --- |
| `focus="Keep URLs"` | `prompt=DEFAULT_COMPACTION_PROMPT + "\nPreserve source URLs."`, or a complete replacement prompt |
| `summarizer=model_or_name` | `llm=model_or_name`; explicitly wrap native provider models with `PydanticAIModel` |
| `summary_tokens=2048` | Omit for automatic budgeting, or use `max_summary_tokens=2048` for an intentional text ceiling |
| `keep_turns`, `keep_steps`, `keep_first_turns`, `preserve_turns` | `keep_last_steps=N`; retention now spans complete steps across turns rather than pinning whole turns |
| `summarize(messages, *, max_tokens) -> str` | `summarize(request: CompactionRequest) -> Summary` |
| Applied events with omitted token counts | Supply required integer `before_tokens` and `after_tokens` |

Removed arguments have no compatibility aliases. Explicit `summarizer` is
mutually exclusive with `llm` and `prompt`. Prompt factories receive immutable
history, retained context and instructions as separate reference inputs.

Conversation state is now format **3** and standalone audit envelopes are
version **6**. Checkpoints and JSON stores remain format **3**, containing the
new state format. Older state/audit values are rejected without migration;
retain old application environments when their stored conversations must remain
readable. See the [compaction guide](docs/guides/compaction.md) for current contracts.

## 0.15.1 (2026-11-10)

This documentation-only patch release records the Compaction API design handoff.
Runtime APIs, dependencies and persisted formats are unchanged from 0.15.0.

### Documentation

- Add the [Compaction API proposal](docs/contributing/compaction-api.md) with
  developer-facing examples, rationale, migration planning and implementation
  acceptance criteria. Link it from the contributor roadmap and documentation
  navigation.
- Describe proposed `llm`, replaceable `prompt`, `keep_last_steps`, whole-request
  context targets and before/after event measurements as future work. These
  settings and event additions are not implemented in this release; the
  [compaction guide](docs/guides/compaction.md) remains the current API contract.

### Upgrade from 0.15.0

Existing applications require no changes. No application or persistence migration
is required. Conversation state remains format **2**, checkpoints and JSON stores
format **3**, and standalone audit envelopes version **5**.

## 0.15.0 (2026-11-10)

This release adds declarative method registrations and scoped output decisions,
and fixes skill parsing. No API or persistence migration is required from 0.14.0.
Conversation state remains format **2**, checkpoints and JSON stores format **3**,
and standalone audit envelopes version **5**.

### Added

- Export `registration(recipe)` from `harnessed.kernel` for third-party method
  declarations. It attaches a `Registration` without wrapping the callable or
  changing its signature, composes with `@tool` and `@hook` in either order, and
  copies declaration metadata when extending wrappers. Dependencies are collected
  before activation; each mount receives the newly bound method and owns resources
  through its supplied scope. See [third-party declarations](docs/guides/plugins.md#third-party-method-declarations).
- Export `PrepareOutput` and `OutputDecision` from `harnessed.hooks` for phased
  completion. Session-scoped hooks run after `PrepareRequest` and before output
  preparation and token checks. `DEFER` withholds native JSON constraints and the
  reserved `final_answer` tool; validation follows the effective request schema
  without consuming correction attempts for progress text. Compose with `next_()`
  to enforce the declared contract at completion. The turn retains its declared
  output identity for restoration; final-summary steps remain unstructured. See
  [structured output](docs/guides/structured-output.md#apply-the-contract-only-after-work-finishes).

### Fixed

- Skill names now accept lowercase Unicode alphanumeric characters and single
  hyphens, trim surrounding whitespace and normalize with NFKC. Directory matching
  uses the same normalization.
- Unquoted YAML frontmatter scalars retain their literal string values, including
  numeric names, boolean-like descriptions and metadata versions. The isolated
  loader still rejects duplicate keys and unsafe tags.

### Documentation

- Shorten the README and contributor entry point, replace duplicated release
  history with links to this changelog, and update the documentation index.

### Upgrade from 0.14.0

Existing applications require no changes. Third-party decorators can replace
private declaration metadata writes with `registration(recipe)`. Output policies
default to `ENFORCE`; when opting into `DEFER`, keep continuation and completion
rules in the owning plugin. Existing persisted data needs no migration.

## 0.14.0 (2026-11-08)

This minor release introduces a restricted plugin activation scope, upgrades the
optional MCP integration, and adds public library and hook tracing. It includes
breaking API changes from 0.13.0. Persistence versions are unchanged: conversation
state is format **2**, checkpoints and JSON stores are format **3**, and standalone
audit envelopes are version **5**.

### Breaking changes

- Rename the tool execution deadline keyword `timeout` to `timeout_seconds` on
  `@tool`, `ToolRegistry.tool()`, `ToolRegistry.register()` and `ToolSpec`.
  A finite positive number overrides `AgentLoop(tool_timeout=...)`; omission or
  `None` inherits it. Shell command `timeout` and approval response `timeout`
  keep their existing names.

- The optional MCP integration now requires MCP SDK 2.3+ and FastMCP 4.1.2+.
  Replace custom `httpx.Auth` handlers with `httpx2.Auth`; custom transports must
  implement FastMCP 4's `transport_options` contract. SDK OAuth callback handlers
  return `AuthorizationCodeResult` instead of `(code, state)` tuples. The built-in
  HTTP client negotiates modern sessionless connections and falls back to legacy
  servers.
  Bind machine-to-machine OAuth credentials with `issuer=` as described in the
  [MCP guide](docs/guides/mcp.md). Multi-round input results fail without retrying
  the approved tool call.

- Tracer span names are used verbatim. Custom tracer integrations should use
  explicit names such as `harnessed.model` for runtime-equivalent spans and keep
  library names in their own namespace. Replace internal
  `span(scope, name, ...)` calls with public `harnessed.tracing.span(name,
  scope=scope, ...)`; canonical `Tracer` and `Span` identities are unchanged.
- Truncated trace content now remains valid JSON with `application/json` MIME,
  rather than a sliced `text/plain` prefix. Inspect the truncation markers and
  parse the JSON; extremely small budgets may retain only a placeholder.

- Class `Plugin.setup()` and `teardown()` are async methods accepting exactly one
  `scope: PluginScope` parameter, imported from `harnessed.kernel`. The concrete
  view provides resource and registration operations while composition and
  closure stay with the framework. Add the parameter to previously parameterless
  methods. Deferred `Instructions.from_factory` callbacks also receive this view;
  their existing session/activation ownership is preserved. Standalone kernel
  `PluginBase`, function plugins and application `session.scope` retain `Scope`.
  See the [activation contract](docs/guides/plugins.md#activation-scope-and-lifecycle-contract)
  and [design rationale](docs/contributing/plugin-scope.md).

### Added

- Tool `timeout_seconds` also accepts a synchronous resolver receiving the mounted
  plugin. It runs once per activation after setup and captures the validated
  deadline for that registration. Returning `None` inherits the loop default;
  reactivation resolves it again. External tools retain numeric deadlines.
- Add public `@traced` and `record(...)` helpers based on Browserrig's existing
  sync/async decorator pattern. Function identity and source metadata are cached
  at decoration; signatures and coroutine kind are preserved. Nested spans,
  concurrent tasks, errors and cancellation restore the active parent, while
  untraced sessions cannot record into their parent's span. Arguments and return
  values are not captured automatically. Use blocks inside generator functions.
- Capture bounded, filtered/redacted turn input and final/partial output on root
  spans, including accepted structured output. Capture portable tool definitions,
  resolved settings and output schemas in independently bounded model fields.
  Filters receive corresponding new `TraceContentKind` values; account for these
  copies when omitting sensitive content across all trace fields.
- Add provider-independent `harnessed.tracing.current()` and `span()`, explicit
  `Scope`/`PluginScope` selection, isolated ambient bindings and optional
  `OpenTelemetryTracer(trace_hooks=True)` invocation spans. Kernel instrumentation
  remains standard-library-only and preserves normal dispatch semantics.
- Preserve structured trace content when truncating and report original lengths
  and omitted item counts after filtering and redaction.

### Upgrade from 0.13.0

1. Add `scope: PluginScope` to higher-level async plugin `setup()` and `teardown()`
   methods and update deferred instruction factory annotations. Import the view
   from `harnessed.kernel`; keep full `Scope` for standalone kernel plugins and
   application composition. See the [plugin lifecycle guide](docs/guides/plugins.md#activation-scope-and-lifecycle-contract).
2. Replace tool declaration and registry `timeout=` keywords with
   `timeout_seconds=`. Keep `AgentLoop(tool_timeout=...)`, shell command timeouts
   and approval response timeouts unchanged. See [tool deadlines](docs/guides/tools.md#cancellation-and-parallel-work).
3. Upgrade the `mcp` extra together with custom authentication and transports:
   use `httpx2.Auth`, forward `transport_options`, return
   `AuthorizationCodeResult` from custom OAuth callbacks, and bind machine
   credentials to `issuer=`. See the [MCP migration guide](docs/guides/mcp.md).
4. Import library instrumentation from `harnessed.tracing`. Supply span names
   verbatim and use `span(name, scope=...)` for explicit scope selection. Update
   content filters for the new turn input/output and model definition/settings
   kinds; parse truncated content as JSON. See the [tracing guide](docs/guides/tracing.md).
5. Existing 0.13.0 snapshots, checkpoints, JSON stores and audit envelopes retain
   their format versions; no persistence migration is required for this release.

## 0.13.0 (2026-11-07)

This minor release makes plugin service bindings explicit, separates run handles
from live streams, and uses ordinary messages for conversation input and request
enrichment. It also consolidates approval timeouts and the public event API.
It contains breaking API and persistence changes from 0.12.0: conversation state
is format **2**, checkpoints and JSON stores are format **3**, and audit envelopes
are version **5**. Earlier formats are rejected without automatic migration.

### Breaking changes

- `session.stream()` now yields `RunStream[T]`, a specialized `RunHandle[T]`
  with live event iteration and `aclose()`. Plain handles from `submit()` expose
  only `id`, `done()`, `result()` and `cancel()`; remove attempts to iterate or
  close their nonexistent observation. Import `RunStream` from `harnessed` for
  streaming-specific annotations. Result, cancellation and stream context
  lifetime rules are unchanged.
- Plugin service fields now use `needs(Service)` for required activation-bound
  bindings and `observes(Service)` for nonblocking `Service | None` bindings,
  imported from `harnessed.kernel`. Replace `dependency(T)` with `needs(T)` and
  `dependency(T, optional=True)` with `observes(T)`; the old factory is removed
  without aliases. Both bind before setup, remain stable through cleanup, and
  create fresh activations and `PluginState` when their provider binding changes.
  Observing does not react to mutations inside the same service instance.
- Higher-level `Plugin.setup()` and `teardown()` reject `Inject` parameters during
  composition. Declare their services as `needs(T)` or `observes(T)` fields and
  access them through `self`; a plain `scope: Scope` remains supported for owned
  resources. Standalone kernel `PluginBase` and function plugins retain lifecycle
  injection. Tool and hook `Inject[T]` stays call-scoped and adds no plugin needs.
- Tool parameters must explicitly use `Inject[ToolContext]`. Unmarked positional
  and keyword-only `ToolContext` parameters fail registration with a migration
  hint. The marker excludes framework parameters from model schemas, including
  scripted tool references and parameter-object tools.
- Configure all approval response timeouts with `Approvals(timeout=...)`; remove
  `AgentLoop(approval_timeout=...)`. Guards, in-tool questions, SDK requests and
  forwarded approvals now inherit this same default. Per-question `timeout=`
  replaces it in either direction; omission and `None` inherit it. Approval waits
  preserve the asking task's remaining tool execution budget, and unavailable
  in-tool approvals return `ToolStatus.UNAVAILABLE`.

- Model input now uses ordinary messages throughout. Remove `context=` from
  `Agent.run()` and session `run()`, `submit()` and `stream()`; put task background
  in the input string or add request-only messages in a `PrepareRequest` hook.
  `ModelRequest.append_message(message)` returns an extended immutable request.
  `ConfigureRequest` is folded into `PrepareRequest`.
- Replace `await session.add_context(text)` with
  `await session.append_message(UserMessage(text))`; import `UserMessage` from
  `harnessed.models`. This appends durable conversation input without starting
  work. The restricted plugin `SessionContext` exposes the same operation.
- Replace `observe(Observation(source, content, refs=refs))` with
  `observe(UserMessage(content), source=source, refs=refs)`. The `Observation`
  container is removed. Pending coalescing, full text/image retention and
  inclusion receipts remain; supplied message IDs are preserved.
- Remove `ContextValue`, the public `DynamicContext` service and
  `Plugin.context_description`. Plugins contribute current facts through their
  own `PrepareRequest` hooks. Skills and Rules retain feature-owned instruction
  state independently of conversation text; runtime mount guidance is scoped to
  its request hook. No compatibility aliases are provided.
- Conversation state is format **2**, execution checkpoints and JSON-store
  envelopes are format **3**, and audit-event envelopes are version **5**.
  `message.appended` replaces `context.message`; `plugin.instructions.changed`
  records feature state without producing context XML. Start new prototype
  snapshots, stores and audit logs; old formats are rejected without migration.
  Rename `ContextMessageEvent` to `MessageAppendedEvent`, `ContextLifetime` to
  `MessageLifetime`, and `ContextValueChangedEvent` to `PluginInstructionsChangedEvent`.

- Plugins can no longer resolve the application `Session` from their scope.
  `Inject[Session]`, `needs(Session)` and `needs=(Session,)` now report a
  missing service. Use `event.session` in hooks, or declare `SessionContext` from
  `harnessed.services` for setup, tools and teardown. Replace `session.steer(...)`
  with `context.inbox.steer(...)`. `SessionContext` stays available while
  dependent plugins tear down. Applications reach the same view through
  `session.plugin_context`. `Subagents` now depends on `SessionContext` and the
  session control instead of the full session.
- Agents collect plugin instruction blocks by default, after `instructions=` and
  in resolved plugin-list order. Remove `prompt=SystemPrompt.from_plugins()` where
  it only enabled collection; keep `from_plugins(*parts, format=...)` for fixed
  content or a format. A prompt built with the `SystemPrompt` constructor now
  omits plugin blocks instead of raising `ConfigError`; `print(agent.prompt)`
  lists the omitted plugins. `PluginOrder` and the `order=` argument are removed,
  and `SystemPrompt.plugin_order` becomes the boolean `collects_plugins`.
- Open turn streams with `async with session.stream(...) as run`. The context
  yields `RunStream[T]`: iterate it for typed events, await `run.result()` for
  the same terminal result independently of observation, or `await run.cancel()`
  to cancel only that queued or active run. Context exit closes observation and
  its approval responder without aborting execution. Other queued inputs survive
  targeted cancellation; cancellation waiters do not own cleanup.
- Use `async with session.use(plugin, ...)` for a temporary capability, or
  `handle = await session.mount(plugin, ...)` for a manually managed lifetime.
- Configure display and JSON integration metadata with
  `@tool(presentation=ToolPresentation(...))`, including `title`, `tags`, `icons`,
  `annotations` and `meta`. Native registry registration uses the same argument.
  Typed Python application `metadata=` stays separate.
- `Agent.run(content, ...)` now accepts `str | UserMessage` consistently with session
  operations. Replace an explicit `prompt=` keyword with `content=`.
- `result.require_output()` returns the original validated value only for a
  completed turn; incomplete turns raise `OutputUnavailable` with their stop
  reason. Existing `result.output` remains available for validated-value inspection.

- Runtime hook events carry `event.session: SessionContext` instead of the
  application `Session`. The context keeps `id`, `status`, `log`, `inbox`,
  `approvals`, `tools`, `observe()`, `append_message()` and `emit()`; `run()`,
  `use()`, `aclose()` and `scope` are no longer reachable from a hook. Resolve
  services with `Inject[T]`, or declare `SessionContext` from `harnessed.services`
  as a plugin dependency. Compare sessions in hooks by `event.session.log`.
- Import `Scope` and `ScopeClosed` from `harnessed.kernel` in place of `Context`
  and `ContextClosed`. The root SDK no longer exports the container type.
  Replace `session.ctx` with `session.scope` and use `scope: Scope` for kernel
  parameters, including `scope=` keywords on service and runtime APIs. The old
  kernel module and names have no aliases.
- Configure `Approvals` with `allow=` and `ask=` instead of `trust=` and
  `require=`. Precedence is `deny`, `ask`, `allow`, `confirm`, `readonly`,
  `policy`, then `default`; explicit application rules now precede the callable
  policy. Select fallback defaults with `Approvals(default=PolicyDecision.ALLOW)`
  or `Approvals(default=PolicyDecision.ASK)`; the misleading `allow_all()` and
  `ask_all()` factories have been removed. Tool flags still precede the fallback.
  `@tool(confirm=True)` requests approval unless application selectors override
  it; combining it with `readonly=True` raises `TypeError`.
- Replace `ApprovalGate` with `ToolApprovalGuard` from `harnessed.plugins`.
  It retains independent gating for local or external tools across approvals-slot
  replacement. Its options and scoped grants retain their existing semantics.
- Rename the open stream return annotation `EventStream[T]` to `StreamItem[T]`.
  Import it from `harnessed.events`. `StreamEvent[T]` remains the closed built-in
  stream union. Streams now also include `ToolExecutionStartedEvent` before tool
  progress, so exhaustive consumers must handle that variant.
- `InboxTarget.NEXT_TURN` and `NEXT_STEP` now serialize as `"next_turn"` and
  `"next_step"`. Update literal routing values and stored inbox payloads;
  hyphenated values are no longer accepted.
- Built-in durable and transient events now share the public `DurableEvent` and
  `TransientEvent` bases with custom events. `SessionEvent` is their common root;
  use `DurableEvent` for persistence checks and custom persisted classes. Replace
  `BuiltinEvent` annotations with `LogEvent | StreamEvent[T]` where needed.
- Import `RuleTriggeredEvent` and `RuleAction` from `harnessed.plugins.rules`.
  Rules events are plugin-declared; readers of `rule.triggered` records must
  register `Rules.events`. Missing declarations fail strictly. Core no longer
  exports `EventKind.RULE_TRIGGERED`; use the event's plugin-owned discriminator.
- Update event tag consumers: `turn.start` → `turn.started`, `turn.end` →
  `turn.ended`, `step.start` → `step.started`, `step.end` → `step.ended`,
  `model.usage` → `model.usage.recorded`, `model.cache` → `model.cache.metrics`,
  and `context.changed` → `plugin.instructions.changed`. Matching `EventKind` members
  now use `TURN_STARTED`, `TURN_ENDED`, `STEP_STARTED`, `STEP_ENDED`,
  `MODEL_CACHE_METRICS`, `SESSION_CONTROL_CHANGED` and `SESSION_STATUS_CHANGED`.
- Replace `CacheMetricsEvent` with `ModelCacheMetricsEvent`,
  `AgentControlChangedEvent` with `SessionControlChangedEvent`, and the terminal
  stream `TurnFinishedEvent[T]` with `TurnResultEvent[T]` (`turn.result`,
  `EventKind.TURN_RESULT`). `TurnEndedEvent` remains the durable outcome record.
  Import the new classes from `harnessed.events`; there are no aliases.
- Rename `Kit` to `PluginPack`, `KitPromptPolicy` to `PluginPackPromptPolicy`
  and `ResolvedKit` to `ResolvedPluginPack`. Update imports from `harnessed`
  and references to these types; the old names have no compatibility aliases.
- Rename `PluginDescription.kit_path` to `PluginDescription.pack_path`, including
  descriptions nested in replacement histories and exclusions. Update attribute
  access and keyword construction accordingly.
- The pack rename preserves composition behavior: ordered plugin defaults,
  nesting, slot overrides, `without()` exclusions and optional prompt strategies.

### Added

- Inspect model-visible tools through the read-only `session.tools` mapping and
  its `.names` set. `harnessed.services` explicitly exports injectable prompt and
  tool services, plus the `SessionTools` view type.
- `session.tools.explain(name)` inspects the current registration even when
  unavailable to the model. `ToolExplanation` and `ToolAvailability` from
  `harnessed.services` distinguish missing services, disabled tools, available
  tools and absent registrations. Tools of waiting plugins are not registered.

### Fixed

- Reject additive user messages whose ID is still queued in the inbox, before
  retaining assets or admitting an event. Previously, appending the same message
  as a queued run silently consumed its input and left its handle unresolved,
  including after cancellation. The rejected append leaves history, the queue
  and the stored revision unchanged; use a fresh `UserMessage` for additive input.
- Correct the README and custom-event guide to use `Inject[ToolContext]`.
- Keep historical upgrade instructions in this changelog and remove the
  version-specific migration paragraph from the README.

### Upgrade from 0.12.0

1. Start new conversation snapshots, stores and audit logs. State format **1**,
   checkpoint/store format **2** and audit format **3** from 0.12.0 are rejected.
   The current versions are **2**, **3** and **5**, respectively. Back up older
   application data; there is no automatic migration or tool replay.
2. Replace `session.add_context(text)` with
   `session.append_message(UserMessage(text))`. Remove `context=` from run, submit
   and stream calls. Use input text for task background and `PrepareRequest`
   hooks returning `request.append_message(...)` for request-only facts.
   Replace `observe(Observation(...))` with `observe(UserMessage(...), source=...)`.
   Move `ContextValue`/`DynamicContext` usage to feature-owned request hooks;
   `ConfigureRequest` is now part of `PrepareRequest`.
3. Rename kernel `Context`/`ContextClosed` to `Scope`/`ScopeClosed`, and
   `session.ctx` to `session.scope`. Replace `dependency(T)` with `needs(T)` and
   optional dependencies with `observes(T)`. Move lifecycle `Inject` parameters
   to these fields; explicitly mark tool context parameters `Inject[ToolContext]`.
   Plugins and runtime hooks receive `SessionContext` from `harnessed.services`
   instead of the application `Session`; steer through `context.inbox.steer(...)`.
4. Open streams with `async with session.stream(...) as run` and annotate them
   `RunStream[T]`. Handles from `submit()` are `RunHandle[T]` without event
   iteration or `aclose()`. Context exit closes observation; `cancel()` targets
   execution. Use `session.use(...)` for scoped mounts and `await session.mount(...)`
   for manually managed handles.
5. Remove `prompt=SystemPrompt.from_plugins()` where it only enabled plugin
   instruction collection, which is now the default. Preserve explicit strategies
   that add text or set a format. Rename `Kit` and its related types to
   `PluginPack`, `PluginPackPromptPolicy` and `ResolvedPluginPack`; use `pack_path`
   in composition descriptions. See the example below.
6. Replace approval `trust=`/`require=` with `allow=`/`ask=`, the removed all-tools
   factories with explicit `default=PolicyDecision.ALLOW`/`ASK`, and `ApprovalGate`
   with `ToolApprovalGuard`. Put response timeouts on `Approvals(timeout=...)`
   instead of `AgentLoop(approval_timeout=...)`. Per-question positive timeouts
   replace the default; omission and `None` inherit it.
7. Update event names and tags using the breaking-change list above, including
   `TurnResultEvent`, `StreamItem`, `MessageAppendedEvent` and
   `PluginInstructionsChangedEvent`. Import plugin-owned rule events from
   `harnessed.plugins.rules` and supply `Rules.events` to audit readers. Use
   `ToolPresentation` for display/JSON integration metadata, `content=` for the
   `Agent.run()` keyword, and `require_output()` only for completed turns.

```python
from harnessed import PluginPack, PluginPackPromptPolicy, ResolvedPluginPack
from harnessed.plugins import Filesystem

workspace = PluginPack("workspace", [Filesystem(".")])
resolved: ResolvedPluginPack = workspace.resolve(prompt=PluginPackPromptPolicy.OMIT)
for plugin in resolved.description.plugins:
    print(plugin.pack_path)
```

Run the renamed offline example with
`uv run python -m examples.36_plugin_packs`.
See [plugin packs in 0.13.0](https://github.com/mathisarends/harnessed/blob/v0.13.0/docs/guides/plugins.md#publish-library-defaults-with-pluginpack).

## 0.12.0 (2026-11-04)

This minor release adds parent-owned subagent sessions and replaces the named
session context service with additive conversation input. It includes a breaking
API change from 0.11.0. Conversation snapshots remain state format **1**,
execution checkpoints and JSON-store envelopes remain format **2**, and standalone
audit envelopes remain version **3**. No storage migration is required.

### Breaking changes

- Replace the public `session.context` service with
  `await session.add_context(content: str)`. It appends a user-role text
  contribution for subsequent model requests without starting a turn, waking an
  idle agent or invoking the model. Await the write before starting dependent
  work; configured stores commit it before the method returns.
- Migrate `await session.context.set("constraints", "Include source URLs.")` to
  `await session.add_context("Include source URLs.")`. Contributions are additive:
  repeated text creates separate messages, with no names, replacement, removal or
  deduplication. They persist in conversation history across turns and restoration,
  and follow ordinary compaction rather than preserving an exact latest value.
  Use `Agent(instructions=...)` for fixed rules and `ContextValue` plugins for
  changing named facts. Inspect retained input through `session.messages` or
  `session.snapshot().history`; plugin-owned named facts remain in snapshot
  `context`. The old session API has no compatibility alias. Storage formats
  remain unchanged.

### Subagents

- Add optional `spawn`, `status`, `send`, `wait` and `cancel` tools. Spawned tasks
  can outlive a coordinator turn within the parent session and notify its inbox
  on completion. Status requests ask the child explicitly, share pending requests
  and forward late answers without completing its task or opening another driver.
- Retain bounded runtime snapshots and guidance events through persistence and
  idle parent boundaries. Drain background work on parent abort, failure, close
  and plugin removal. Keep `max_depth=1` as the configurable default; children
  cannot raise an ancestor's limit.
- Add `Subagents` with parallel delegation to isolated child sessions, explicit
  task context, depth/call/turn limits and parent-owned cancellation and cleanup.
- Add durable parent/child links, lifecycle events, routed approvals and progress,
  `session.children`, `session.parent` and recorded `session.tree_usage` inspection.
  Interrupted delegations are marked without automatically replaying child tools.
- Add a core child-session factory protocol, an offline example and a guide.

### Documentation

- Lead model configuration with `provider:model` strings. Explain when to use
  `PydanticAIModel` for generation defaults or wrap a native provider model.
- Document additive context, subagent ownership, approvals, background controls,
  persistence and recovery, with executable offline examples.

### Upgrade from 0.11.0

1. Replace `session.context.set(name, value)` with
   `await session.add_context(value)` when the value is additive conversation
   input. Await it before starting dependent work. Use `ContextValue` plugins
   for changing named facts and `Agent(instructions=...)` for fixed rules;
   `session.context.remove(name)` has no additive equivalent.
2. Keep existing snapshots and stores. The storage format versions are unchanged;
   context input lives in retained message history rather than the snapshot's
   plugin-owned named `context` mapping. Ordinary compaction applies.
3. Configure `Subagents` explicitly to enable delegation. Give each specialist
   the required task context and its own plugins and tool policies. Use an
   explicit parent session scope for background tasks; closing that scope
   cancels and drains its children. A restored parent marks unfinished children
   interrupted instead of replaying their tools.

See [additive context in 0.12.0](https://github.com/mathisarends/harnessed/blob/v0.12.0/docs/guides/context.md#add-context-without-running-the-agent),
[subagents](docs/guides/subagents.md) and the
[subagent guide](docs/guides/subagents.md).
Run `uv run python -m examples.41_subagents` and
`uv run python -m examples.42_background_subagents` for offline delegation examples.

## 0.11.0 (2026-11-02)

This minor release adds opt-in session persistence, atomic application-owned
projections, OpenTelemetry content filtering and explicit kit resolution.
The ephemeral default and explicit `SessionState` continuation remain available.
Conversation snapshots remain state format **1** and standalone audit envelopes
remain version **3**. New execution checkpoints and JSON-store envelopes use
format **2**.

### Added

- Add immutable `SessionCommit` and `SessionChange` values. Stores receive the
  checkpoint with all new, ordered durable events since their last acknowledged
  save, enabling atomic application-owned message/projection writes. Retain
  changes through background batching, compaction and turn closure; reopening
  does not re-emit historical changes. Add an executable SQLite transaction
  example with no SDK dependency in the repository layer.

- Expose a frozen, Pydantic-validated `SessionCheckpoint` from `harnessed.sessions`.
  Stores receive typed state, built-in events, controls and resources instead of
  an opaque string. Application adapters own the mapping to their existing
  repository models. Custom events round-trip as immutable `CheckpointExtension`
  values without requiring a store-side plugin catalog.

- Add opt-in `Agent(store=...)` and `agent.session(id=..., restore_outputs=...)`.
  Import `SessionStore` and `StoredSession` from `harnessed.sessions` to keep the
  root SDK small. Applications implement the structural contract directly in their
  conversation repository, with `StoredSession` values and atomic revision checks.
- Ship `harnessed.integrations.json.JsonSessionStore(root=...)` without an extra.
  Hashed IDs, atomic replacement and OS locks protect local checkpoint updates.
  No session files are written without an explicitly configured store.
- Coalesce intermediate state with one owned background writer, offload JSON
  encoding and acknowledge input, model/tool intent, receipt, pause and terminal
  barriers only after commit. `session.flush()` explicitly commits pending state;
  closing drains the writer. Background failures reach live callers and streams.
- Avoid duplicating image and text resources already present in the checkpoint
  baseline. Restore deliberately paused
  turns, limits, queues, approval grants, images and spilled text. Interrupted
  active work is repaired without automatically repeating external tool actions.

- Capture OpenTelemetry conversation and tool content with
  `capture_content=ContentCapture.redacted(*secrets)`. Register strings or
  `SecretText` wrappers, including Pydantic `SecretStr`, without a settings
  dependency. Literal values are masked throughout captured messages, tool
  arguments/results and subsequent model history before size limits. Exception
  text is separately enabled. Registered values are snapshotted and omitted from
  the policy's representation.
- Add a synchronous OpenTelemetry `content_filter` for application-specific
  transformations and field omission. Filters receive detached `TraceContent`
  values. Redaction also covers their replacements. Processing failures omit
  content with a marker while preserving the agent's outcome.
- Expose `Kit.resolve()` with explicit `KitPromptPolicy` and a frozen
  `ResolvedKit` containing resolved plugins and composition provenance.

### API and storage boundaries

- Unreleased prototype changes: `save_session` accepts `commit: SessionCommit` and
  `StoredSession.checkpoint` replaces `StoredSession.payload`. JSON encoding moves
  to store implementations; typed in-memory stores need no serialization. The JSON
  store envelope and execution checkpoint both use format **2**; unreleased format
  **1** is rejected rather than migrated.
- Stored sessions use execution-checkpoint format **2**, distinct from
  terminal `SessionState` format **1** and audit-event envelope **3**. Raw state
  JSON and former JSONL archives cannot be opened as execution checkpoints; there
  are no legacy migrations or `MemorySessions` / `JsonlSessions` aliases.
- A persistent paused session now remains recoverable after closure. Its live
  handles still close; reopen by ID and call `resume()`. Ephemeral session closure
  continues to discard queued and paused work. Python stacks and plugin state are
  not restored. Pending structured work requires explicit validator registration.
- Revision checks prevent lost updates, not concurrent external side effects.
  API servers own per-conversation execution coordination and store/pool lifetime.

### Upgrade from 0.10.0

1. Existing ephemeral agents and `SessionState` continuation need no API or format
   migration. Persistence is opt-in; `agent.session(id=...)` requires `store=`.
2. To retain conversations across requests or processes, configure
   `Agent(store=JsonSessionStore(root=...))` or implement `SessionStore` from
   `harnessed.sessions`. Save `commit.checkpoint` and any domain projections of
   `commit.changes` in one transaction with an atomic revision check. Reopen by
   ID, and register `restore_outputs` before resuming structured work.
3. If testing an unreleased persistence prototype from `main`, replace string
   payloads and checkpoint-only saves with `SessionCommit`; read
   `StoredSession.checkpoint` on load. Back up prototype data and start a format
   **2** store. Format **1** execution checkpoints and old JSONL archives have no
   automatic migration. These prototype APIs were not part of 0.10.0.
4. To capture trace content with literal secret masking, use
   `ContentCapture.redacted(*secrets)` from
   `harnessed.integrations.opentelemetry`. Add `content_filter=` for
   application-specific transformations; content capture remains opt-in.
5. Use `kit.resolve(prompt=KitPromptPolicy.INCLUDE)` to inspect or flatten a kit,
   or `OMIT` to omit kit prompt strategies recursively. Explicit prompt plugins
   and selected recipes' instruction contributions remain intact.

See [sessions](docs/guides/sessions.md), [tracing](docs/guides/tracing.md) and
[kit resolution in 0.11.0](https://github.com/mathisarends/harnessed/blob/v0.11.0/docs/guides/plugins.md#resolve-a-kit-into-flat-recipes).
Run `uv run python -m examples.38_session_store`,
`uv run python -m examples.39_typed_session_store` and
`uv run python -m examples.40_atomic_session_store` for offline persistence examples.

## 0.10.0 (2026-11-01)

This minor release replaces instruction descriptors and placement policies with
complete plugin instruction blocks collected in explicit plugin-list order. It
includes breaking prompt and kit APIs from 0.9.0. Conversation snapshots remain
state format **1** and the standalone audit-event envelope remains version **3**.

### Breaking changes

- Replace instruction descriptors, `@instructions`, `instruction_refs()`,
  `InstructionRef` / `InstructionProvider`, `PluginInstructions`, `Unplaced`,
  `SystemPrompt(exclude=..., unplaced=...)` and kit fragments with one plugin
  contract: override synchronous `Plugin.instructions() -> SystemPrompt`.
  Return actual content; use module constants for static text. The base method
  returns an empty document. No transitional aliases are retained.
- Reserve the Python method name `instructions` for synchronous prompt content.
  Rename tool implementation methods using that name; `@tool(name=...)` can
  preserve their model-facing tool name. Async providers and tool-decorated
  instruction methods are rejected at class definition.
- Rename `Agent(system_prompt=...)` to separate `instructions="..."` caller text
  and `prompt=SystemPrompt(...)` configuration. Caller text is prepended and
  does not replace a kit's prompt strategy.
- Collect plugin instructions explicitly with
  `SystemPrompt.from_plugins(order=PluginOrder.AS_LISTED, format=...)`.
  The keyword-only `order` argument is required. Complete instruction blocks
  follow final configured plugin-list order; nested kits expand at their list
  position, removals contribute nothing, and slot replacements retain the
  inherited position. Setup order does not affect prompt order. Selected
  providers run once per agent, after composition. Missing collection raises
  `ConfigError` before providers run; plugin providers cannot request collection.
- Replace `Kit(fragments=...)`, `kit.instructions` and `kit.fragment(...)` with
  `Kit(prompt=SystemPrompt.from_plugins(order=PluginOrder.AS_LISTED))`.
  Kit prompts use normal slot precedence. Parent defaults override child kits;
  explicit agent prompts override kit defaults. Conflicting siblings require a
  direct choice. Order policy and completion components explicitly in the list.
- Built-in Filesystem, Shell, BackgroundShell, Spill and Skills now implement
  `instructions()`; their `usage` / `catalog` attributes are removed. To change
  or omit guidance, override the complete method. Runtime `SectionDelivery`
  remains explicit and evaluates the new method once per mount activation.

### Added

- Accept `None` content parts in `SystemPrompt` and `None` plugins in Agent and
  Kit lists. Other unsupported values remain errors. `Instructions` remains a
  plain text/file/session-factory value, with outer-document formatting and
  session-owned effects. Repeated content is retained without identity checks.

### Fixed

- Preserve the waterfall event's result type in `Context.dispatch` and
  `EventBus.dispatch`, including generic hooks. Static checking now rejects
  synchronous and asynchronous `default=` terminals with incompatible results
  instead of accepting `Any` or widening the event's result contract. This does
  not add runtime validation of callback return values.

### Development

- Upgrade the locked Smelt CLI to 0.4.0 and enforce module cycles, definition
  ordering, necessary future imports, explicit optional defaults and test
  conventions in prek and CI. Design review hints remain advisory; warnings
  fail checks without a debt baseline. See the
  [Smelt policy](docs/contributing/smelt.md).
- Add Pylint to the locked development tools, prek and CI for control flow,
  collection mutation during iteration and override contracts. Ruff retains
  lint/format ownership and ty checks consumer typing contracts. Run
  `uv run pylint harnessed examples scripts` alongside the other
  [contributor checks](docs/contributing/development.md).

### Upgrade from 0.9.0

1. Replace `Instructions` descriptors and `@instructions` methods with one
   synchronous `instructions(self) -> SystemPrompt` method per plugin. Return
   strings, plain `Instructions` values or nested content documents inside it.
   Keep the method pure and configuration-only; use `Instructions.from_factory`
   for session-owned effects and async content. The `Instructions` value remains
   public; its descriptor behavior and the decorator are removed.
2. Replace `Agent(system_prompt="...")` with `Agent(instructions="...")` for
   caller text. Pass document configuration through `prompt=SystemPrompt(...)`
   or `prompt=SystemPrompt.from_plugins(order=PluginOrder.AS_LISTED)`.
3. Remove `PluginInstructions`, instruction references, `exclude=` and
   `unplaced=`. Select `from_plugins(order=PluginOrder.AS_LISTED)` whenever a
   selected plugin overrides `instructions()`, even if it returns an empty
   document. Override that method to change or omit the plugin's whole block.
4. Replace kit fragments with `Kit(prompt=SystemPrompt.from_plugins(...))`.
   Review the final plugin list, including slot replacements; place policy and
   completion plugins where their complete blocks should appear. Agent caller
   text precedes fixed document content, followed by collected plugin blocks.
5. Replace built-in `.usage` / `.catalog` references and `instruction_refs()`
   inspection with the method contract and `agent.prompt` inspection. Rename
   tools whose Python method is named `instructions`; preserve the model-facing
   name with `@tool(name="instructions")` if needed.
6. Review `default=` terminals passed to kernel dispatch against the event's
   declared result type. Keep runtime mount delivery explicit with
   `SectionDelivery.CONTEXT` or `SectionDelivery.IGNORE`.
7. Keep existing state-format **1** conversation snapshots and version **3**
   standalone audit envelopes; this release requires no storage migration.

The kit can own the collection strategy while the application supplies caller
text:

```python
from harnessed import Agent, Kit, Plugin, PluginOrder, PromptFormat, SystemPrompt


class Guidance(Plugin):
    def instructions(self) -> SystemPrompt:
        return SystemPrompt("Use focused changes.")


workspace = Kit(
    "workspace",
    plugins=[Guidance()],
    prompt=SystemPrompt.from_plugins(
        order=PluginOrder.AS_LISTED,
        format=PromptFormat.MARKDOWN,
    ),
)
agent = Agent(instructions="Help with the workspace.", plugins=[workspace])
```

See [prompt composition](docs/guides/context.md) and
[kit composition in 0.10.0](https://github.com/mathisarends/harnessed/blob/v0.10.0/docs/guides/plugins.md#publish-library-defaults-with-kit) for
provider timing, ordering and slot precedence.

## 0.9.0 (2026-11-01)

This minor release adds typed plugin recipes, explicit instruction placement,
plugin kits, Pydantic tool parameter objects and multi-event hooks. It includes
breaking plugin, dependency and prompt APIs from 0.8.0. Conversation snapshots
remain state format **1** and the standalone audit-event envelope remains
version **3**.

### Added

- Add `@tool(params=MyParams)` for a Pydantic `BaseModel` whose fields form the
  top-level tool argument schema. The method receives one validated model object;
  injected services and `ToolContext` stay separate. Preserve aliases, constraints,
  validators and default factories while enforcing strict input validation and
  rejecting extra fields. `RootModel` and combining `params` with `parameter_fields`
  are rejected. Existing per-parameter schemas remain unchanged. See
  [Pydantic parameter objects](docs/guides/tools.md#pydantic-parameter-objects).
- Extend installed-wheel verification to typed configuration objects, activation
  dependency fields and mandatory instruction placement. The distribution smoke
  test uses the current API on every supported CI platform and Python version.
- Add `Plugin[MyConfig]` with an explicit `config=MyConfig(...)` object. The type
  argument declares runtime schema selection and typed `self.config` once,
  including through generic inheritance. Configurationless plugins keep plain
  `Plugin`. The recipe and its activations retain the same frozen config object.
  The complete recipe example now also declares `FILE_EVENTS`, emits a typed
  event through `ToolContext.emit` and observes it with an independent `@hook`.
- Add typed `dependency(Service)` fields from `harnessed.kernel`: each field
  declares both a stable activation binding and its lifetime requirement.
  `dependency(key, optional=True)` captures a service or `None` without blocking
  startup and restarts on appearance, disappearance or provider replacement.
  Normalized `PluginSpec.needs` / `.observes` also drive composition descriptions
  and startup diagnostics; named keys, Protocols, inheritance and overrides work.
- Add kit-owned prompt fragments: place `kit.instructions` explicitly, or define
  `Kit(..., fragments={"instructions": (recipe, child_kit), "name": (...)})` and
  select `kit.fragment("name")`. Fragments preserve library-owned ordering,
  omit removed recipes and include selected slot replacements through nesting.
  Individual instruction references retain exact recipe identity.
- Add `harnessed.testing.mount_plugin(recipe, services=(Service(Contract, fake),))`
  to yield a typed active instance with guaranteed cleanup and a tool registry,
  without an agent or model. `PluginHandle.instance` exposes the current kernel
  activation. See `uv run python -m examples.37_plugin_recipes` for the new API.
- Add `Kit(name, plugins)` and immutable `kit.without(*types)` for library-owned
  plugin defaults. Direct entries override child-kit exports by explicit slot;
  conflicting sibling kits require a local direct decision regardless of nesting.
  Class and service-key equality never imply replacement. Built-in agent plugins
  remain the final fallback, and removed recipes never mount.
- Add `agent.describe()` returning an immutable `CompositionDescription` with
  final order, kit paths, declared dependencies/services, replacement histories
  and exclusions. See the [composition guide](docs/guides/plugins.md) and offline
  example `uv run python -m examples.36_plugin_kits`.
- Support `@hook(EventA, EventB, ...)` to forward several event types to one
  sync or async handler. The handler accepts every listed event, usually through
  a union annotation, while retaining event, result and continuation type checks.
  Shared handlers support injected dependencies; `priority` and `prepend` apply
  to every listener, and plugin disposal removes all of them. Observer and
  waterfall events cannot share a decorator. See the
  [hook guide](docs/guides/tools.md#hook-signatures) for examples and the behavior
  of repeated or overlapping event keys.

### Development

- Replace the development dependency `pre-commit` with `prek`. Run
  `uv run prek run --all-files`; existing contributors replace installed Git
  hooks once with `uv run prek install --force`. Hook definitions remain in
  `.pre-commit-config.yaml`.
- Adopt the locked Smelt CLI 0.3.0 architecture and convention checks in
  prek and CI. The executable policy is `smelt.yaml`; see the
  [contributor guide](docs/contributing/smelt.md) for its invariants and scope.

### Breaking changes

- Pass prompt content directly as positional arguments:
  `SystemPrompt("Help with documents.", workspace.instructions, "Answer concisely.")`.
  Replace `SystemPrompt(sections=parts)` with `SystemPrompt(*parts)`; `format`,
  `exclude` and `unplaced` remain keyword-only options. The `sections=` constructor
  keyword is removed.
- Remove `Config = MyConfig`, the repeated `config: MyConfig` declaration and
  arbitrary configuration keyword forwarding from the Plugin base constructor.
  Use `class Files(Plugin[FilesConfig])` and
  `Files(config=FilesConfig(max_read_bytes=100_000))`. Missing, wrong-model and
  mutable configurations fail before activation. Existing typed feature
  constructors retain their signatures and build explicit models internally.
- Rename prompt content `SystemSection` to `Instructions`, `@system_section` to
  `@instructions`, bound/provider types to `InstructionRef` / `InstructionProvider`,
  and `PluginSections` to `PluginInstructions`. The renderer plugin formerly
  exported as `harnessed.plugins.Instructions` is now `PromptRenderer`. No aliases
  are retained. Plugin metadata inspection is `plugin.instruction_refs()`.
- Require explicit placement or exclusion for every selected plugin instruction,
  including empty content, a string system prompt, and no application prompt.
  `SystemPrompt` defaults to `Unplaced.ERROR`; `PluginInstructions()` and explicit
  `Unplaced.APPEND` remain visible opt-ins for accepting future contributions.
  Coverage errors precede provider calls and file reads. Class docstrings remain
  developer documentation and never become model instructions.
- Replace class-level `Inject[T]` with `name = dependency(T)`. Call-scoped `Inject`
  retains its existing behavior and does not declare lifetime requirements.
  Dependency fields are read-only and available only during an activation,
  including teardown and owned cleanup. Optional field changes reset activation
  state. Extra instance `needs=` cannot remove field or registration requirements.
- Default `Plugin.create_instance()` now replays explicit constructor arguments
  instead of shallow-copying arbitrary attributes. Constructors must be repeatable
  configuration/declaration code; allocate resources in setup. Constructor-created
  containers are fresh per activation, while explicitly supplied clients retain
  identity. Custom factories define sharing explicitly. Plugin configuration
  models must be frozen, and `plugin.config` cannot be replaced.
- Direct tool calls on recipes or disposed activations raise `RuntimeError`.
  Declarative tool and prompt references remain available on recipes; prepared
  calls keep their original activation and never follow replacement registrations.
- Resolve plugin composition before collecting prompt contributions and event
  declarations. Replaced and excluded plugins no longer contribute metadata or
  execute configuration-derived prompt providers. Explicit plugin groups follow the
  final resolved order, including the inherited slot position of replacements,
  rather than the original supplied list. Explicit references to discarded
  recipes fail instead of following a replacement.

### Upgrade from 0.8.0

1. Replace Config aliases and repeated annotations with `Plugin[MyConfig]`.
   Pass `config=MyConfig(...)` to plugins inheriting the base constructor.
   Custom constructors use `super().__init__(config=MyConfig(...))`; plain
   configurationless plugins continue to call `super().__init__()`.
2. Rename instruction declarations and decorators to `Instructions` and
   `@instructions`. Use explicit `SystemPrompt(files.usage, ...)` or
   `kit.instructions`; omit contributions with `exclude=(files.usage,)`.
   Replace `SystemPrompt(sections=parts)` with `SystemPrompt(*parts)` and rename
   the built-in renderer plugin to `PromptRenderer`.
3. Replace service attributes `backend: Inject[Backend]` and duplicate `needs`
   entries with `backend = dependency(Backend)`. Use `optional=True` for stable
   optional bindings, and keep extra `needs` for requirements without an attribute.
4. Make constructors repeatable, keep models frozen, and move acquisition into
   setup with Context cleanup. Use the active instance for direct tool tests via
   `mount_plugin`. Review deliberate sharing in custom `create_instance` methods.

For the kit-composition additions:

1. Replace library-specific default merging and mirrored agent subclasses with
   `Kit` factories where useful. Declare namespaced slots on replaceable
   capabilities. Existing direct plugin lists and explicit lifetime `needs`
   retain their contracts; no service-key or class-based replacement is inferred.
2. When prompt order matters, use an explicit `SystemPrompt` referencing selected
   recipes. Remove references to discarded recipes or point them at the selected
   replacement. A `PluginInstructions()` rest slot includes remaining selected sections.
3. Resolve conflicting sibling-kit slots with a direct entry at their shared
   boundary. Resolve internal kit conflicts inside that kit. Inspect
   `agent.describe()` before opening a session to review the resulting decisions.

## 0.8.0 (2026-10-30)

This minor release replaces automatic session archives with explicit conversation
state and adds an application-owned OTLP/HTTP provider helper. It includes
breaking session, persistence and output-restoration API changes from 0.7.0.
Conversation snapshots use state format **1**; older JSONL archives are not
accepted or automatically migrated. The standalone audit-event envelope remains
version **3**.

### Explicit conversation state (breaking)

- Replace automatic agent-owned session archives with immutable `SessionState`.
  Continue with `agent.run(prompt, state=state)` or `agent.session(state=state)`;
  export through `result.state` or an idle `session.snapshot()`. Applications own
  storage, conversation keys, expiration and competing writers.
- Add a validated state format **1**, including retained context, provider replay
  data and referenced image/spill bytes. JSON import/export performs no storage
  I/O. Unknown versions and corrupt resources fail explicitly.
- Compaction releases discarded context and runtime indexes. Completed turns'
  execution buffers are released after result delivery. Earlier snapshots and
  caller-held results remain independent owners of their data.
- Remove `MemorySessions`, `JsonlSessions`, `Durability`, `SessionStore`,
  `SessionPersistence`, `SessionRepository`, `agent.sessions`, ID-based reopening,
  `restore_outputs`, fork APIs and ordered `EventLogCodec` persistence. Remove
  storage-only `SessionLocked`, `LogTailRecoveredEvent` and `InMemoryPersistence`.
- Conversation snapshots restore idle conversations at terminal turn boundaries.
  Live pause/resume, streaming, tools and local cancellation cleanup remain.
  Paused executions, pending inbox work, approvals, processes and Python plugin
  objects are not restored. Approval grants and Rules counters start fresh in a
  new live session. Custom audit events can be stored externally through hooks.

### OpenTelemetry provider lifecycle

- Add `otlp_provider()` in `harnessed.integrations.opentelemetry` as an async
  context manager around an application's agents and sessions. It creates a
  `TracerProvider`, `BatchSpanProcessor` and OTLP/HTTP exporter without replacing
  the global provider. Install `harnessed[otel]` to use the optional integration.
- Require a nonempty `service_name`; accept an explicit trace ingestion endpoint
  and resource attributes. Standard OpenTelemetry environment variables configure
  exporter endpoints, headers, timeouts, resources and sampling. Explicit values
  take precedence, with `service_name` overriding the `service.name` resource.
- Shut down the owned provider outside the event loop after application work,
  including setup failures, application errors and task cancellation. Shutdown
  attempts to export pending batches; it does not confirm backend ingestion.
  Close sessions before leaving the provider context. Closing a session or
  unmounting `OpenTelemetryTracer` does not shut down a shared provider.
- Expand the [tracing guide](docs/guides/tracing.md) with application lifespan,
  shared-provider and environment configuration examples. Add an `--otlp` mode
  to `uv run python -m examples.29_tracing`; the default remains an offline
  console example. Cover batched HTTP delivery and cleanup with local collectors.

### Upgrade from 0.7.0

1. Remove `MemorySessions`, `JsonlSessions`, durability configuration and custom
   archive backends. Replace ID-based reopening and `agent.sessions` access with
   application-owned storage and explicit `SessionState` values. The application
   owns conversation keys, authorization, revisions, expiration and deletion.
2. Continue with `agent.run(prompt, state=state)` or `agent.session(state=state)`.
   Save `result.state.to_json()` after a terminal turn; load it with
   `SessionState.from_json(payload)`. Use `session.snapshot()` only while idle,
   with no queued inputs. Omit `state` to start a new conversation.
3. Back up older JSONL archives and their `.assets` and `.files` directories before
   upgrading. They cannot be passed to `SessionState.from_json()`; there is no
   automatic archive migration. Start new state-format-1 conversations or arrange
   an application-specific conversion before upgrading. New snapshots contain
   retained image and spill bytes, without sidecar resource directories.
4. Replace fork APIs with independent runs receiving the same immutable snapshot.
   Paused executions, queued work, pending approvals and live processes cannot
   be restored. Live pause/resume and cancellation still work within one session;
   approval grants and Rules counters start fresh when a new session opens.
5. Remove `restore_outputs` and configure the desired output validator or
   `OutputContract` on each new turn. Snapshots retain conversation messages and
   provider replay state, not Python validators, agent configuration or plugins.
6. Store complete audit histories externally through subscriptions or hooks.
   Conversation snapshots retain working context rather than an execution archive;
   ordered `EventLogCodec` persistence is removed. The standalone audit-event codec
   keeps its own versioned envelope.
7. Existing OpenTelemetry providers continue to work. To adopt `otlp_provider()`,
   open it once around sharing sessions and pass its result to
   `OpenTelemetryTracer(tracer_provider=provider)`. Content capture remains an
   explicit tracer option and is disabled by default.

See the [session guide](docs/guides/sessions.md),
[structured-output guide](docs/guides/structured-output.md) and examples 14 and 17
for explicit state and application-owned storage.

## 0.7.0 (2026-10-30)

This minor release adds typed model settings, immutable multimodal observations,
session-owned image assets and opt-in background shell commands. It includes
breaking model, message and observation API changes from 0.6.0 and advances the
session record format from **2** to **3**. See the upgrade steps below.

### Model configuration and replay state

- Add immutable `GenerationSettings` on models and typed per-turn overrides.
  Move `max_tokens` out of `AgentLoop` and `ModelRequest` into settings; expose
  JSON provider-specific options through `provider_options`.
- Keep model selection on the configured `Model`. Remove `ModelRequest.model`
  and record the selected `ModelInfo` on `ModelRequestedEvent.model`. Requests,
  structured output and compaction use the captured model binding throughout.
- Require `PydanticAIModel(native_model)` when passing a native model to `Agent`.
  Custom model implementations now expose `settings: GenerationSettings`.
- Replace raw assistant provider dictionaries with `ProviderState`, including
  format/version and provider/model identity. Clear state with `None` when
  deliberately discarding signed replay data; incompatible bindings fail explicitly.

### Background shell commands

- Add the explicit `BackgroundShell` plugin with start, live output inspection,
  stdin/EOF, process-tree termination and session-inbox completion notifications.
  Existing `Shell`/`ShellTools` tools remain unchanged. See the
  [developer guide](docs/guides/background-shell.md) and offline example 35.

### Message names and multimodal observations

- Rename `System`, `User`, `Assistant` and `ToolReply` to `SystemMessage`,
  `UserMessage`, `AssistantMessage` and `ToolMessage` in `harnessed.models` and
  throughout the SDK. Remove the old class names; `user()` and `system()` remain
  convenience constructors.
- Replace `Observation.full` and `.summary` with one immutable `content` value:
  text or a tuple of text and image parts. Automatic `PreStep` capture still
  uses `session.observe()`. Recorded snapshots keep their complete content,
  identity and position until compaction or an explicit retention policy.
- Compact observations and their images together in the same request. Existing
  `Compaction(keep_steps=5, ...)` retains five completed steps in the active turn
  plus the current step. Between compactions, previous snapshots stay unchanged.
- Make `LatestObservationOnly()` an explicit one-snapshot-per-source policy and
  remove `max_summaries`. Omitting it retains snapshots until compaction.
- Remove `ObservationForm`. Each `IncludedObservation` now carries `source`,
  `refs`, `turn_id`, `step` and `message_id`. A receipt covers the complete final
  text/image message; editing text or removing an image removes its receipt.

### Session storage

- Include the model, observation and receipt changes in one canonical format,
  version **3**. Reject versions 1 and 2 without rewriting their logs; remove
  legacy request-ID synthesis. No automatic format migration is provided.
- Store inline images from observations, user inputs and tool results as typed
  `ImageReference(AssetRef(...))` values. JSONL writes the binary data once per
  session under `<id>.assets/<sha256>` before committing a referencing event.
  Historical requests retain references rather than Base64 payloads.
- Resolve only images selected for the model request, after compaction and budget
  checks. File I/O runs off the event loop; a per-session LRU reuses encoded images
  with a 16 MiB payload / 256-entry limit. Oversized images bypass the cache.
- Read local image attachments directly into the asset store. Applications can
  use `session.assets.put(bytes, media_type=...)` and `ImageReference` to avoid a
  Base64 round trip. External HTTP image URLs remain external.
- Reopen image histories without loading image files. Verify size and SHA-256 on
  reads, copy referenced images when opening forks, and remove the asset namespace
  when deleting a session. Missing fork images fail before writing the fork log.
- Keep cache management, image normalization, fork-copy helpers and concrete asset
  backends internal. Expose read-only `session.assets` / `log.assets` ownership and
  `log.resolve_request(request)` for manual replay. `AssetRef.verify(bytes)` remains
  available to custom backends; `File`/`Image` conversion helpers are private.
- Extend custom `SessionStore` implementations with `assets(session_id)` returning
  an `AssetStore`. Low-level persisted `SessionLog` construction requires an
  explicit asset store too. Memory sessions retain deduplicated binary assets in memory;
  JSONL sessions retain them on disk. Compaction does not delete audit assets.

### Session cleanup

- Share one cleanup operation across concurrent `session.aclose()` calls. Every
  successful close waits for driver shutdown and resource cleanup; cancelling one
  caller leaves cleanup running for the remaining callers. Release live resources
  once through `SessionClosing`, including background shell processes.

### Upgrade from 0.6.0

1. Import `GenerationSettings` from `harnessed.models` and configure generation
   defaults on the model. Pass typed per-turn overrides to `session.run()` or
   `submit()`. Move `max_tokens` out of `AgentLoop` and `ModelRequest`, and put
   provider-specific JSON options in `provider_options`.
2. Give custom models a `settings: GenerationSettings` attribute. Wrap native
   provider models in `PydanticAIModel` explicitly. Read selected model metadata
   from `ModelRequestedEvent.model` instead of `ModelRequest.model`. Move defaults
   from `ModelInfo` to the model. Configure `ModelSummarizer` with the desired model
   directly instead of using `model_name`. Replace the `Model` service to select
   a different model for subsequent steps; a prepared step keeps its captured binding.
3. Replace raw assistant `provider_state` dictionaries with `ProviderState`.
   Use `None`, rather than `{}`, when deliberately discarding replay state.
4. Import `SystemMessage`, `UserMessage`, `AssistantMessage` and `ToolMessage`
   from `harnessed.models` in place of their old short class names.
5. Pass `Observation(source, content, refs=())` instead of full and summary text.
   Put screenshots in the same content tuple as their text. Omit
   `LatestObservationOnly` to retain snapshots until compaction, or instantiate
   it without arguments to keep only the latest per source. Review budgets
   because old observations are no longer shortened after every step.
6. Use final inclusion refs and explicit turn/step/message identities instead
   of `ObservationForm` or message-ID parsing. Browser integrations can replace
   request-time image insertion with multimodal observations. The default
   compaction summarizer reads text and captions, not image pixels; record
   important visual findings as text if they must survive summarization.
7. Implement `SessionStore.assets(session_id)` in custom storage plugins. Consumers
   of recorded messages and tool results must accept `ImageReference` alongside
   `ImagePart`. Use `session.assets.read(ref.asset)` for bytes, or
   `await session.log.resolve_request(request)` for a provider-ready request.
   Back up each JSONL log together with its `.assets` and `.files` directories.
8. Back up version-2 sessions and start a new version-3 store. Existing published
   formats are not migrated. See the [context guide](docs/guides/context.md),
   [model guide](docs/guides/models.md) and [session guide](docs/guides/sessions.md).
9. Opt in to `BackgroundShell` alongside `Shell` or an explicitly registered
   backend. Keep the session context open while jobs are needed. Running handles
   and captured output are not restored from persisted sessions or forks.

For example, configure defaults on the model and override them per turn:

```python
from harnessed import Agent
from harnessed.models import GenerationSettings, PydanticAIModel

model = PydanticAIModel(
    "openai:gpt-4.1",
    settings=GenerationSettings(max_tokens=4096, temperature=0.2),
)
agent = Agent(model=model)

# Inside an async function:
# result = await agent.run("Give a short answer.", settings=GenerationSettings(max_tokens=512))
```

## 0.6.0 (2026-10-30)

This release adds explicit Docker and Bubblewrap sandboxes and hardens MCP
transport failures and cleanup. It includes breaking shell/filesystem backend
changes from 0.5.0; the session record format remains version **2**.

### Sandbox integrations and backend contracts

- Add explicit Docker and Bubblewrap sandbox integrations, shared shell/filesystem
  backends, session-owned cleanup, bounded copy workspaces and binary exports.
  Bubblewrap verifies cgroup-v2 limits; both fail rather than falling back to local
  execution. Native runtime dependencies remain optional.
- Expose the full filesystem tool set through `FilesystemTools` and interpret
  `ShellTools(cwd=...)` in the selected backend's filesystem. Add a typed factory
  contract for additional sandbox backends and native-runtime opt-in tests.
- Expose ready `shell` and `file_system` services through the sandbox lifecycle
  contract and `sandbox.services(session)`. Keep worker transport internal and add
  bounded binary reads to filesystem backends for explicit exports.
- Preserve sandbox startup timeout errors, include queueing in request deadlines,
  use a common UnicodeError decoding contract and reject oversized file ranges
  rather than silently shortening them. Execute sandbox grep in one worker request
  and cache Docker helper source per backend. ShellTools only configures tool
  arguments; backend environment and capture limits belong to the backend.
- Add the [sandbox guide](docs/guides/sandboxes.md), typed backend extension
  contracts and the offline `uv run python -m examples.34_sandbox` example.
  CI exercises the native Docker integration on Linux/Python 3.12; Bubblewrap
  runtime tests require an explicitly configured Linux host and rootfs.

### MCP transport reliability

- Close unusable MCP connections and hide their tools after protocol errors,
  invalid tool responses, terminated HTTP sessions and stdio disconnects.
  Malformed transport messages fail promptly; ordinary tool `isError` results
  leave the connection available. Failed operations are not automatically retried.
- Wake all pending MCP calls when cancellation, timeout or unmount closes their
  shared connection, and drain the owned request tasks during cleanup.
- Apply a five-second network inactivity timeout to HTTP session termination so
  an unresponsive DELETE endpoint cannot indefinitely block mount cleanup.
- Add real-socket HTTP coverage for stateful/stateless JSON and SSE sessions,
  OAuth discovery, PKCE, token refresh/reuse, redirects, credential forwarding,
  parallel calls, failures and cleanup. Extend stdio tests for process crashes,
  malformed output, minimal environment inheritance and literal arguments.
- Document MCP deployment trust boundaries, server isolation and resource limits
  in the [MCP guide](docs/guides/mcp.md#deployment-boundary).

### Upgrade from 0.5.0

1. Move `env` and `max_output_bytes` from `ShellTools(...)` to the supplied
   `LocalShell(...)` or sandbox integration. `ShellTools` now accepts only `cwd`,
   `timeout` and `max_timeout`. When using `Shell(implementation=...)`, configure
   environment and capture limits directly on that backend; supplying these
   options to `Shell` as well raises `ValueError`. `Shell` still accepts them
   when it owns its default local backend.
2. Interpret `ShellTools(cwd=...)` relative to the selected backend's filesystem.
   It is no longer resolved to an absolute host path during mount. Sandboxes
   require workspace-relative paths. Custom `ShellBackend` implementations must
   include queueing and launcher startup in timeouts, propagate `TimeoutError`
   on expiry and avoid automatically replaying failed commands.
3. Extend custom `FileSystemBackend` implementations with bounded
   `read_bytes(path, *, limit=None)` and
   `grep(query, *, pattern="**/*", limit=100) -> SearchResult` methods. Import
   `SearchResult` and the optional `search_files` fallback from
   `harnessed.plugins.filesystem`. Invalid UTF-8 raises `UnicodeError`; requested
   ranges that exceed a backend's byte budget must raise `ValueError` rather
   than silently truncate. Implement remote grep in the backend to batch work.
4. Review tool allowlists and prompt composition when mounting `FilesystemTools`:
   it now declares `usage` guidance and exposes discovery, editing and deletion
   as well as reading and writing. Runtime mounts must explicitly select
   `section_delivery`, as for other plugins with system sections. Ordinary
   mutating tool calls still use the existing approval policy.
5. Keep existing version **2** session stores; no migration is required from
   0.5.0. Sandbox files are not persisted with the conversation or snapshotted
   by forks. Export copied results before session close; reopening creates a
   fresh runtime. Failed MCP connections now hide their tools and reject later
   calls; create a fresh connection instead of retrying on the closed mount.

Sandbox integrations are opt-in and need no new Python extra. Install and
configure the native runtime and its image/rootfs explicitly, then compose the
sandbox with `ShellTools()` and `FilesystemTools()`. Existing `Shell` and
`Filesystem` plugins continue to own their local backends. See the
[sandbox guide](docs/guides/sandboxes.md) for resource controls, direct typed
services, exports and deployment boundaries.

## 0.5.0 (2026-10-30)

This release adds tool metadata, action-chain boundaries, reserved final-step
summaries and correlated compaction/model activity. It extends the event and hook
contracts from 0.4.0; the session record format remains version **2**.

### Tool metadata and action chains

- Add `@tool(metadata=(...))` with typed, process-local annotations. Import
  `ToolInfo`, `ToolMetadata` and `ToolChain` from `harnessed`. Policy, execution and
  result-review hooks expose the captured registration through `event.tool`,
  including for schema-defined external tools. Missing registrations have
  `tool=None`; metadata is neither sent to the model nor automatically persisted.
- Add `ToolChain.STOP_AFTER` for a sequential boundary after earlier parallel
  calls finish, and `ToolResult(..., break_chain=True)` for a dynamic boundary.
  Unstarted later calls in the response receive `ToolStatus.SKIPPED` without
  approval or execution; already-started parallel calls finish normally. Break
  signals survive result review and persistence, including crash recovery.
- See [tools and hooks](docs/guides/tools.md) for metadata lookup, external
  registration and the exact denial, failure and parallel-execution behavior.

### Step progress and final summaries

- `PreStep` exposes the effective `max_steps`, `remaining_steps` (including the
  current step), `is_last_step` and `is_final_step`. Turn-start records capture
  the resolved step limit and final-step policy for pause/reopen.
- Add opt-in `AgentLoop(final_step=FinalStepPolicy.SUMMARIZE)`, importing the
  policy from `harnessed.plugins`. The last available step becomes a text-only
  summary within the existing limit. Runtime execution blocks any returned tool
  calls, and continuation hooks cannot extend the limit. The default remains
  `FinalStepPolicy.NONE`.
- A reserved summary ends with `StopReason.MAX_STEPS` and `completed=False`.
  Structured-output runs expose the summary through `.text`; `.output` raises
  `OutputUnavailable`. Token budgets and provider failures may prevent a summary.
  See [step progress](docs/guides/sessions.md#step-progress-and-a-reserved-summary).

### Compaction, model activity and event documentation

- Add transient `CompactionStartedEvent` and `CompactionFinishedEvent`, correlated
  by `compaction_id`, with applied, discarded, failed and cancelled outcomes.
  `CompactionAppliedEvent` remains the durable history projection and records
  estimated token savings rather than provider billing.
- Add typed `ModelAttemptStartedEvent`, `ModelRetryScheduledEvent` and
  `ModelAttemptFinishedEvent`, and forward `ModelRequestedEvent` and
  `ModelRequestFailedEvent` to UI streams. Provider retries, context recovery and
  structured-output correction retain separate counters and correlation.
- Adapters can report observed provider attempts through chunks or awaited,
  task-scoped `report_model_diagnostic()` callbacks. Hidden SDK counters remain
  unknown; this telemetry adds no provider retry policy and does not change
  provider exception behavior. Runtime retry correlation is persisted on model
  requests; transient activity is not replayed.
- Document durable versus transient events, request/turn completion, cancellation
  and partial results in the [event reference](docs/reference/events.md) and
  [streaming guide](docs/guides/streaming.md). Add the offline basic-stream example
  `uv run python -m examples.33_basic_stream`.

### Upgrade from 0.4.0

1. Pass the effective keyword-only `max_steps=` when manually constructing
   `PreStep` events. Hook consumers can use `remaining_steps`, `is_last_step` and
   `is_final_step` instead of deriving progress from recipe defaults.
2. Update exhaustive stream/event handlers for compaction and model activity, and
   tool-result handlers for `ToolStatus.SKIPPED` and `break_chain`. A failed model
   request or finished attempt does not itself finish a turn; inspect
   `TurnFinishedEvent.result` for the run outcome. Keep unknown retry counts as
   `None` rather than treating them as zero.
3. Keep existing version **2** session stores; no format migration is required
   from 0.4.0. Update strict application schemas for the new defaulted fields on
   model requests, turn starts and tool results before reading 0.5.0 records.
   Older readers may reject those records. Existing paused turns without a
   resolved step limit use the reopening agent's configured limit.
4. Tool metadata, action-chain boundaries and final summaries are opt-in.
   Existing tools continue their chain by default. If enabling summaries for
   `output=T` runs, check `completed` before accessing `.output`; a reserved
   summary is an incomplete text result, not a validated `T`.

### Client integration examples

Pin `harnessed==0.5.0` together with the provider extras your application uses.
The examples below use only public application imports. Existing clients can
keep their current defaults; enable each new behavior explicitly.

#### Tool metadata, captured hooks and a context boundary

Mount `Workspace()` in `Agent(plugins=[...])`. The state belongs to the mounted
plugin. A workspace switch still requires the application's ordinary approval
decision; after execution starts, it stops unstarted calls from the same response:

```python
from dataclasses import dataclass

from harnessed import Plugin, PluginState, ToolChain, ToolResult, tool
from harnessed.hooks import Next, ReviewToolResult
from harnessed.kernel import hook


@dataclass(frozen=True)
class AuditTag:
    category: str


class Workspace(Plugin):
    active = PluginState[str](lambda: "default")

    @tool(metadata=(AuditTag("workspace"),), chain=ToolChain.STOP_AFTER)
    async def switch(self, name: str) -> str:
        self.active = name
        return f"Active workspace: {name}"

    @tool(readonly=True, metadata=(AuditTag("workspace"),))
    async def inspect(self) -> str:
        return self.active

    @hook(ReviewToolResult)
    async def review(self, event: ReviewToolResult, next_: Next[ToolResult]) -> ToolResult:
        result = await next_()
        tag = event.tool.metadata.get(AuditTag) if event.tool is not None else None
        return result.with_note(f"Audit category: {tag.category}") if tag else result
```

`metadata` allows one immutable value per exact Python type. Its values stay
process-local; write an application event if they must survive reopening. The
same `event.tool` snapshot is available in `ToolPolicy` and `ExecuteTool`; it
retains the originally scheduled registration even if a name is rebound.

`STOP_AFTER` cannot be combined with `parallel=True`. A denial or disabled tool
does not break the chain; an attempted boundary tool does, including on error or
timeout. For a dynamic boundary return `ToolResult("State changed", break_chain=True)`
or set the flag in result review. Already-started parallel calls complete normally.
Handle `ToolStatus.SKIPPED` as an explicit unexecuted result; it has no execution
receipt and requests no approval. Neither a chain break nor a skipped call ends
the whole turn: the next model step may continue within its existing limits.

#### Reserve a final summary without treating it as validated output

Pass your configured model to this function. A normal structured run exposes a
validated `Answer`; a reserved final summary is read only through `.text`:

```python
from pydantic import BaseModel

from harnessed import Agent
from harnessed.models import Model
from harnessed.plugins import AgentLoop, FinalStepPolicy


class Answer(BaseModel):
    summary: str


async def report(model: Model) -> str:
    agent = Agent(
        model=model,
        plugins=[AgentLoop(max_steps=4, final_step=FinalStepPolicy.SUMMARIZE)],
    )
    result = await agent.run("Summarize the findings.", output=Answer)
    if result.completed:
        return result.output.summary
    return result.text
```

The four-step limit includes the summary: at most three ordinary steps remain.
With `max_steps=1`, the only request is a summary. Per-run `max_steps=` overrides
also determine the reserved step. A summary has no tools or output schema;
unexpected returned tool calls are skipped by the runtime. It ends with
`StopReason.MAX_STEPS` and `completed=False`, never a validated `Answer`.
Provider exceptions still propagate, and a token budget can stop before a summary.

Hook clients import `PreStep` from `harnessed.hooks`. Read `event.max_steps` and
`event.remaining_steps` instead of recipe defaults; the remaining allowance
includes the current step. `is_last_step` can describe an ordinary final step,
while `is_final_step` identifies the reserved summary. Manually constructed
events must now provide `PreStep(session, messages, step, max_steps=effective_limit)`.

#### Extend the live stream consumer

This consumer logs activity, handles skipped calls and explicitly denies approval
requests. Replace that denial with your application's decision path when needed:

```python
from contextlib import aclosing

from harnessed import ApprovalAnswer, Session, ToolStatus, events


async def show(session: Session) -> None:
    async with aclosing(session.stream("Review the workspace.")) as stream:
        async for event in stream:
            match event:
                case events.TextDeltaEvent(text=text):
                    print(text, end="", flush=True)
                case events.CompactionStartedEvent(compaction_id=key):
                    print("Compaction started:", key)
                case events.CompactionFinishedEvent(compaction_id=key, outcome=outcome):
                    print("Compaction finished:", key, outcome)
                case events.ModelRequestedEvent(request_id=key):
                    print("Request submitted:", key)
                case events.ModelRequestFailedEvent(request_id=key, outcome=outcome):
                    print("Request closed:", key, outcome)
                case events.ModelRetryScheduledEvent() as retry:
                    print(
                        "Retry planned:",
                        retry.retry_kind,
                        retry.retry_group_id,
                        retry.attempt,
                        retry.reason,
                        retry.delay_seconds,
                    )
                case events.ModelAttemptStartedEvent() as attempt:
                    print(
                        "Attempt started:",
                        attempt.retry_kind,
                        attempt.request_id,
                        attempt.retry_group_id,
                        attempt.attempt,
                    )
                case events.ModelAttemptFinishedEvent() as attempt:
                    print(
                        "Attempt closed:",
                        attempt.retry_kind,
                        attempt.request_id,
                        attempt.outcome,
                        attempt.attempt,
                        attempt.partial,
                    )
                case events.ToolCallFinishedEvent(call=call, result=result):
                    if result.status is ToolStatus.SKIPPED:
                        print("Not executed:", call.id, call.name)
                case events.ApprovalNeededEvent(request_id=key):
                    await session.approvals.answer(key, ApprovalAnswer.DENY)
                case events.TurnFinishedEvent(result=result):
                    print("Turn finished:", result.stop_reason, result.completed)
```

Ignore event variants the client does not display. For a UI, clear outstanding
activity in a `finally` block on stream failure, cancellation or disconnect;
`TurnFinishedEvent` is emitted on normal stream exhaustion and is not guaranteed
on an error. Request/attempt/compaction completion alone must not mark the turn
complete. `RunResult.completed` describes successful task completion separately
from the end of the stream.

| Wire tag | Client correlation and persistence |
| --- | --- |
| `compaction.started`, `compaction.finished` | Live-only pair keyed by `compaction_id`; finish outcome is `applied`, `discarded`, `failed` or `cancelled` |
| `compaction.applied` | Durable history change; its `id` matches the live pair, and an applied record precedes the successful finish |
| `model.requested`, `model.request.failed` | Durable records keyed by `request_id`; one invocation closes with an assistant message or request failure |
| `model.attempt.started`, `model.retry.scheduled`, `model.attempt.finished` | Live-only diagnostics; separate groups by `retry_kind` and `retry_group_id`, then by `attempt` when known |

`RetryKind`, `RetryReason`, `ModelAttemptOutcome` and `CompactionOutcome` are
available from `harnessed.events`. Provider attempts share one Harnessed
`request_id`; context recovery and output correction create new request IDs in
their respective retry groups. Do not add counters across kinds. `attempt` is
one-based, `retry_count=attempt-1`, and `max_retries` excludes the initial attempt.
Unknown provider counters remain `None`. A finish may lack an observed start;
a scheduled retry may never start if cancellation occurs during backoff.

Reopening restores durable request correlation and applied history, without
replaying transient activity. Session-wide observers can use
`session.subscribe(transient=True)`. Model adapters report only observed SDK
facts through `ModelChunk(diagnostic=...)` or awaited
`harnessed.models.report_model_diagnostic(...)`; the PydanticAI bridge does not
automatically instrument hidden SDK retries. See the
[model adapter contract](docs/guides/models.md#report-observed-sdk-attempts) and
[streaming guide](docs/guides/streaming.md#model-and-retry-activity) for retry scopes,
partial responses and cancellation.

## 0.4.0 (2026-10-29)

This release adds explicit system prompt composition, optional MCP server tools
and conditional tool availability. It includes breaking prompt API changes from
0.3.0; the session record format remains version **2**.

### Explicit system prompt composition

- Replace `Agent(instructions=...)`, `Section` and plugin `guidance` with
  `Agent(system_prompt=...)`, keyword-only `SystemSection` declarations and
  synchronous, configuration-dependent `@system_section` providers.
- Plain `Agent(system_prompt="...", plugins=[...])` stays simple: plugin sections
  append automatically through `Unplaced.APPEND`, in configured plugin and
  declaration order, independent of dependency setup order.
- `SystemPrompt(sections=..., exclude=..., format=..., unplaced=...)` accepts
  strings, individual references, nested documents and `PluginSections(plugin)`
  groups. One `PluginSections()` rest slot per complete prompt is resolved after
  all explicit placements and exclusions, even those appearing later or nested.
- `Unplaced.ERROR` checks complete placement. Open groups and rest slots also
  include future declarations; use individual references without open groups or
  slots to detect newly added sections. There is no DROP policy; exclusions are
  explicit. Duplicate, conflicting and foreign references fail before providers run.
- Add PLAIN (default), XML and MARKDOWN rendering with consistent ordering,
  optional titles, empty-section omission and XML escaping. Remove silent
  content-based deduplication.
- Files and async factories run once per session for configured system text.
  Runtime mounts default to `SectionDelivery.ERROR`; explicit `CONTEXT` owns guidance
  per activation and removes it on suspension or unmount. Provider/factory/setup
  failures roll back mount resources. `IGNORE` skips all section evaluation.
  Historical requests retain delivered guidance without restoring it on reopen.
  The internal rendered-text service is now SystemPromptStore.
- Built-in declarations are `filesystem.usage`, `shell.usage`, `spill.usage` and
  `skills.catalog`. They append by default; place or exclude them through their
  configured recipes. Inspection shows section order, provenance and exclusions.
- Put advice specific to one tool in its description; sections describe shared
  rules and workflows. Runtime delivery leaves system text stable, while new
  tools still change the tool catalog; cache reuse is not guaranteed.
- See the [context guide](docs/guides/context.md) and offline example
  `uv run python -m examples.32_system_prompts` for the new API.

### MCP client

- Add `harnessed[mcp]` and the explicit `harnessed.plugins.mcp.MCP` plugin with
  `http()` and `stdio()` factories, per-mount connections, tool selection,
  namespacing, schema validation, progress and existing approval/output policies.
- Add a typed external-tool registration boundary to core without an MCP
  dependency. Prepared calls retain their registration identity. Cancellation
  closes the mount's connection; calls are never automatically retried.
- Add an offline example using a real MCP subprocess and a guide covering
  ownership, filtering, auth, result mapping and cancellation boundaries.

### Conditional tools

- `@tool(enabled=...)` accepts a bool or a synchronous predicate with `Inject`
  parameters. Instance predicates bind to the tool's mounted plugin. Disabled
  tools disappear from model requests and return an unavailable result when
  called. Conditions are checked before policy/approval and again before execution,
  including after approval or resource waits, without following replaced tool
  registrations. Other tools in the plugin keep their normal availability.

### Upgrade from 0.3.0

1. Replace `Agent(instructions="...")` with `Agent(system_prompt="...")`.
   For instruction lists, use `SystemPrompt(sections=(...))`. Import
   `SystemPrompt`, `SystemSection`, `PluginSections`, `PromptFormat`, `Unplaced`,
   `SectionDelivery` and `system_section` from `harnessed` as needed; `Section`
   is no longer exported.
2. Replace `Section("name", "text")` with
   `SystemSection(title="Name", text="text")`. All section constructors and
   factories are keyword-only: use `SystemSection.from_file(path="AGENTS.md")`
   and `SystemSection.from_factory(factory=callback, title="Name")`. Section
   identity now follows declarations and configured recipes rather than names
   or text; equal content is no longer silently deduplicated.
3. Replace plugin `guidance` attributes or constructor overrides with named
   `SystemSection` declarations or synchronous `@system_section` providers.
   Providers may read recipe configuration, but cannot use injected services or
   per-mount state. Built-ins expose `filesystem.usage`, `shell.usage`,
   `spill.usage` and `skills.catalog`. Place or exclude those references through
   `SystemPrompt`; replace `guidance=None` with an explicit exclusion and replace
   `override=True` sections with an exclusion plus the replacement section.
4. Review runtime `session.use(...)` calls. Plugins with system sections now
   require `section_delivery=SectionDelivery.CONTEXT` to deliver guidance, or
   `SectionDelivery.IGNORE` to omit it. The default raises `ConfigError` before
   mounting such a plugin. Context delivery ends on suspension or unmount and
   is not restored from historical requests when reopening a session.
5. Keep existing version **2** session stores; no record format migration is
   required from 0.3.0. Review rendered prompts and application assertions after
   migrating, including any reliance on text deduplication. MCP and conditional
   tools are opt-in; existing tools remain enabled by default.

For a migrated composition with a file section and built-in tools:

```python
from harnessed import Agent, SystemPrompt, SystemSection
from harnessed.plugins import Filesystem, Shell

agent = Agent(
    system_prompt=SystemPrompt(
        sections=(
            "Inspect relevant code before editing.",
            SystemSection.from_file(path="AGENTS.md", missing_ok=True),
        ),
    ),
    plugins=[Filesystem("."), Shell(".")],
)
```

The built-in sections append automatically. See the
[context guide](docs/guides/context.md) for explicit placement, exclusions and
runtime delivery, and the [MCP guide](docs/guides/mcp.md) for the new optional
integration.

## 0.3.0 (2026-10-29)

This release adds optional OpenTelemetry tracing, explicit plugin lifetime
requirements and session startup validation. It includes breaking composition
changes from 0.2.0; the session record format remains version **2**.

### Added

- Install `harnessed[otel]` and import `OpenTelemetryTracer` from
  `harnessed.integrations.opentelemetry` to export runtime spans to Phoenix,
  Langfuse or other OTLP collectors. The plugin replaces the default `tracer`
  slot and uses an application-owned or global OpenTelemetry provider without
  taking over exporter configuration or provider shutdown.
- Traces cover turns, steps, model requests, tool execution, approval waits and
  compaction, with durable correlation IDs, token usage, reported costs and
  failure outcomes. Parallel tools inherit their own span context. Prompts,
  completions, tool arguments/results and exception messages are excluded by
  default; `capture_content=True` enables bounded content capture. Reasoning,
  opaque provider state and stack traces remain excluded.
- Add an offline tracing example and a
  [tracing guide](docs/guides/tracing.md) covering provider ownership, backend
  configuration, trace parentage and content capture.

### Breaking changes

- Plugin lifetime requirements now use explicit `needs=(...)` declarations.
  `Inject[T]` binds attribute and parameter values without inferring composition
  requirements from class attributes, setup, hooks or function plugins. Declare
  dependencies such as `class Feature(Plugin, needs=(Actions,))` alongside
  `actions: Inject[Actions]`; function plugins use `@plugin(needs=(Actions,))`
  and bundles use `Bundle("name", needs=(Actions,))`. These declarations control
  waiting, teardown and restart when providers disappear or change. Optional
  injection remains optional unless its service is explicitly listed in `needs`.
  Tool declarations retain their `ToolRegistry` registration requirement;
  call-scoped values such as `ToolContext` do not belong in plugin `needs`.
- Agent sessions now reject plugins still waiting for required services with
  `PluginDependencyError` before starting the runtime or resuming queued work.
  Validation runs after `Session`, `SessionLog` and other session services have
  been published and plugin setup has settled. The error's `.issues` tuple names
  all waiting recipes and preserves the identities of their missing service keys.
  Complete compositions need no changes. Supply the missing services, or set
  `Agent(..., plugin_validation=PluginValidation.WARN)` for deliberately deferred
  compositions. Import `PluginValidation` from `harnessed`; warning mode emits
  `PluginDependencyWarning` with the same structured issues. Both diagnostics are
  importable from `harnessed.errors`. Setup failures still propagate in either
  mode. Startup validation also applies to `Agent.run()`. A failed startup closes
  acquired resources without discarding persisted queued input.

### Plugin diagnostics

- `Context.plugin_diagnostics()` exposes immutable snapshots of waiting plugins
  in its shared runtime after `await ctx.settle()`, including nested installs,
  extended scopes and transitively blocked plugins. The standalone kernel's
  deferred dependency behavior and `Context.install(strict=...)` remain unchanged.
  Runtime plugin additions and later service changes retain their temporal
  lifecycle behavior.

### Upgrade from 0.2.0

Audit class attributes, setup parameters, hook parameters and function plugins
annotated with `Inject`. Declare every service that must control the plugin's
lifetime in `needs`, including services accessed through `ctx[key]`:

```python
from harnessed import Plugin
from harnessed.kernel import Inject


class Feature(Plugin, needs=(Actions,)):
    actions: Inject[Actions]
```

Here `Actions` is the application's service type. Previously, the annotation
alone inferred the lifetime requirement. Without explicit `needs`, a missing
required injection now fails resolution instead of suspending the plugin, and
provider replacement does not trigger a remount. Optional injections remain
optional unless their service is listed in `needs`. See the
[plugin guide](docs/guides/plugins.md) for function plugins and bundles.

Provide all required services before opening a session. Incomplete compositions
now raise `PluginDependencyError`, including through `Agent.run()`. If a plugin
deliberately waits for a service added later, set
`Agent(..., plugin_validation=PluginValidation.WARN)` and import
`PluginValidation` from `harnessed`. Inspect the error or warning's `.issues`
to identify waiting plugins and missing service keys. See
[startup validation](docs/guides/plugins.md#session-startup-validation).

Existing version **2** session stores need no format migration from 0.2.0.
Tracing is opt-in; install the model provider's extra separately, for example
`harnessed[openai,otel]`, and close the application-owned telemetry provider
after active sessions have closed.

## 0.2.0 (2026-10-29)

This release introduces breaking event API and session storage changes from
0.1.0. Back up existing sessions and start a new session store after upgrading.
See the [release overview](docs/releases.md) and the migration instructions below
before updating an application.

### Model lifecycle

- Supplied PydanticAI models now enter and exit their native resource context,
  just like models resolved from strings. Pass a native model directly to
  `Agent(model=...)`; an outer model context is optional. PydanticAI keeps shared
  clients open until the last active context exits and reopens them on reuse.
  Explicitly supplied HTTP and provider SDK clients remain caller-owned.

### Breaking changes

- Import built-in event classes directly from `harnessed.events`. The short-name
  namespace modules (`message`, `tool`, `turn`, `step`, `text`, `reasoning`,
  `approval`, `compaction`, `context`, `inbox`, `model`, `output`, `rule`, `session`
  and `spill`) have been removed without compatibility aliases.
- Concrete built-in event classes now have canonical names ending in
  `Event`. Their definitions, imports, type annotations and schema definition
  names use the same names. Update imports and any consumers of JSON Schema
  definition names. Tool lifecycle discriminator changes are listed below.
- Remove `ApprovalRequest` from root SDK imports. Approver callbacks now import
  and annotate `ApprovalRequestedEvent` from `harnessed.events`.
- Import event-related enums directly by their full names, such as `TurnOutcome`,
  `StepOutcome`, `InboxMode`, `ApprovalStatus` and `ToolArgumentsMode`.
- Construct model request and assistant message events with an explicit
  `request_id` keyword. Response usage carries that ID; compaction usage has
  no response ID. Old version 2 JSONL records remain readable with deterministic
  IDs derived during loading.

Common replacements:

| Previous API | New import from `harnessed.events` |
| --- | --- |
| `events.message.Assistant` / core `AssistantMessage` | `AssistantMessageEvent` |
| `events.message.User` / core `UserMessage` | `UserMessageEvent` |
| `events.tool.ExecutionFinished` / core `ToolExecutionFinished` | `ToolExecutionFinishedEvent` |
| `events.tool.Called` / `events.tool.Started` | `ToolCallRequestedEvent` |
| `events.tool.Completed` / `events.tool.Returned` / `events.tool.Finished` | `ToolCallFinishedEvent` |
| `events.tool.CallStarted` | `ToolCallGenerationStartedEvent` |
| `events.turn.Started` / core `TurnStart` | `TurnStartedEvent` |
| `events.turn.Ended` / core `TurnEnd` | `TurnEndedEvent` |
| `events.turn.Finished` / core `TurnFinished[T]` | `TurnFinishedEvent[T]` |
| `events.step.Started` / core `StepStart` | `StepStartedEvent` |
| `events.step.Finished` / core `StepEnd` | `StepEndedEvent` |
| `events.text.Delta` / core `TextDelta` | `TextDeltaEvent` |
| `events.reasoning.Delta` / core `ReasoningDelta` | `ReasoningDeltaEvent` |
| `events.session.StatusChanged` / core `StatusChanged` | `SessionStatusChangedEvent` |
| `harnessed.ApprovalRequest` / `events.approval.Requested` | `ApprovalRequestedEvent` |
| `events.turn.Outcome` | `TurnOutcome` |
| `events.tool.ArgumentsMode` | `ToolArgumentsMode` |

For the remaining events, use the full core class name with an `Event` suffix,
for example `CompactionAppliedEvent` or `ToolPolicyAppliedEvent`.

```python
from harnessed.events import TurnEndedEvent
from harnessed.kernel import hook


@hook(TurnEndedEvent)
async def on_turn(self, event: TurnEndedEvent) -> None:
    print(event.turn_id, event.reason)
```

`TurnEndedEvent` remains the durable turn-end record with a reason;
`TurnFinishedEvent[T]` remains the terminal UI stream notification with a
`RunResult[T]`. `ToolExecutionFinishedEvent` records execution before result
review; `ToolCallFinishedEvent` carries the final reviewed result.

### Tool lifecycle (breaking)

- Replace eight overlapping tool lifecycle events with five explicit phases:
  `ToolCallGenerationStartedEvent`, `ToolCallRequestedEvent`,
  `ToolExecutionStartedEvent`, `ToolExecutionFinishedEvent` and
  `ToolCallFinishedEvent`. Observe `ToolCallFinishedEvent` for the final outcome,
  including denied calls and synthetic recovery errors.
- Request and completion events are durable values also forwarded directly to
  the UI stream. Separate transient started/finished projections and the extra
  reviewed-result checkpoint are removed. The final result is written and
  flushed once, after review and output limiting, in model call order.
- `ToolCallFinishedEvent` contains `call: ToolCall` and `result: ToolResult`;
  `call_id` is available as a property of its call. Raw execution receipts remain
  separate and are never exposed as reviewed results during recovery.
- Replace `tool.called` / `tool.started` with `tool.call.requested`, and
  `tool.completed` / `tool.returned` / `tool.finished` with `tool.call.finished`.
  Generation previews use `tool.call.generation.started` instead of
  `tool.call.started`. Progress and execution tags retain their meanings.
- Session record format version **2** is now required. Version 1 logs are
  rejected explicitly; no migration or compatibility aliases are provided.
  Start a new session store when upgrading persisted applications.

See the [event guide](docs/guides/events.md) for lifecycle phases and the
[GitHub releases](https://github.com/mathisarends/harnessed/releases) for published versions.

### Request and execution migration

For applications already using the flat event API above, apply these additional
changes. Harnessed emits the new events itself; applications constructing audit
events manually must pass the matching request ID.

| Previous code or assumption | Required update |
| --- | --- |
| `ModelRequestedEvent(request)` | `ModelRequestedEvent(request, request_id=...)`; the keyword is required |
| `AssistantMessageEvent(message, ...)` | Add `request_id=...` from the request producing that reply; the keyword is required |
| Synthetic request IDs from counters or `len(log.requests)` | Read `event.request_id` on request, assistant and response usage events |
| Every response usage record can be correlated by position | Match `ModelUsageRecordedEvent.request_id`; compaction usage has `purpose=UsagePurpose.COMPACTION` and `request_id=None` |
| An assistant message is the only model completion signal | Also handle `ModelRequestFailedEvent`, matching the same `request_id` |
| Tool timeout always produces `ToolStatus.ERROR` | Handle `ToolStatus.TIMEOUT` (`"timeout"`) explicitly; `result.is_error` remains true |
| An aborted execution has no receipt | Expect `ToolExecutionFinishedEvent` with `ToolStatus.CANCELLED` (`"cancelled"`); repaired final call results also use this status when execution started |
| Event unions or exhaustive dispatch cover all durable tags | Add `model.request.failed` and `observations.included` |
| A model request is immediately followed by usage or reply data | Expect `ObservationsIncludedEvent` after each request, including `observations=()` |
| Nudge IDs found in prompt text imply delivery | Put IDs in `Observation.refs`; acknowledge matching source refs from `ObservationsIncludedEvent` only when `form is ObservationForm.FULL` |
| Derived observation message ID `observation:{turn_id}:{step}:{source}` | IDs now end in `:{form}`, where form is `full` or `summary`; use provenance events instead of parsing message IDs |

Model failure outcomes are `ModelRequestOutcome.FAILED` (`"failed"`),
`CANCELLED` (`"cancelled"`) and `CONTEXT_EXCEEDED` (`"context_exceeded"`). A
partially emitted response closes with `AssistantMessageEvent(interrupted=True)`;
it does not also emit a failure. Context-limit retries are separate attempts with
new IDs. Observe the execution receipt to close execution activity; keep
`ToolCallFinishedEvent` for the final reviewed call result.

Manual event producers should carry one ID through the whole attempt:

```python
from uuid import uuid4

from harnessed.events import (
    AssistantMessageEvent,
    ModelRequestedEvent,
    ModelUsageRecordedEvent,
)

request_id = uuid4().hex
requested = ModelRequestedEvent(request, request_id=request_id)
usage_record = ModelUsageRecordedEvent(usage, request_id=request_id)
reply_record = AssistantMessageEvent(message, request_id=request_id)
```

To simplify plugins, replace optional dependency fields in `PluginState` and
their setup assignments with `name: Inject[Service]` class annotations. Required
class, setup, hook and tool injections already infer `needs`; retain explicit
`needs=(...)` for dynamic `ctx[key]` lookups. Use `class Feature(Plugin,
provides=True)` instead of `ctx.provide(Feature, self)`. Keep manual `ctx.provide`
when publishing a different object. Inherited `provides=True` uses the class that
declared it; `provides=SomeKey` selects another key. Optional class injections
capture `None` or the available service at mount time and refresh on remount;
per-call injection continues resolving at invocation time.

Import `SessionLog` from `harnessed` instead of
`harnessed.core.session.session`. Existing version **2** JSONL logs written before
request IDs remain readable: loading derives deterministic `session_id:index`
IDs, and missing observation refs default to `()`. Standalone newly constructed
request/reply events require IDs. The version 1 rejection described above was
already introduced by the tool lifecycle change; this update keeps version 2.

### Added

- `Observation.refs` carries application IDs independently of prompt text.
  `ObservationsIncludedEvent` follows each submitted request and lists only
  retained observation messages, with their source, refs and `ObservationForm`
  (`FULL` or `SUMMARY`). Removed, edited or compacted messages are excluded;
  matching ordinary text never implies inclusion. Both metadata and inclusion
  events survive JSONL replay. `SessionLog.included_observations(request)`
  exposes the same provenance query.
- Model request, assistant reply and response usage events carry `request_id`.
  Each submitted attempt receives a fresh ID, including context-limit retries.
  `SessionLog.request(id)` retrieves its submitted snapshot; `request_finished(id)`
  reports whether it has a durable completion. Existing version 2 JSONL records
  without IDs derive stable `session_id:index` identities when loaded.
- Every submitted model request closes with an `AssistantMessageEvent` (including
  interrupted partial replies) or `ModelRequestFailedEvent`. Failure outcomes
  distinguish `FAILED`, `CANCELLED` and `CONTEXT_EXCEEDED`.
- Tool execution starts now receive exactly one execution receipt on cancellation
  and timeout as well as success or error. `ToolStatus.CANCELLED` and
  `ToolStatus.TIMEOUT` identify those outcomes. Resume repair closes orphan model
  requests and tool executions before repairing the turn.
- Export `SessionLog` from the root SDK for plugin injection and log access.
- Class `name: Inject[T]` dependencies resolve before setup on each mount.
  Required dependencies infer `needs`; optional dependencies receive `None`
  when absent. Recipe and disposed-instance access raises `RuntimeError`.
  Deferred annotations compile once per class, including private attribute names.
- `Plugin(..., provides=True)` class metadata publishes the mount under the
  declaring class, inherited unchanged by subclasses. `provides=SomeKey`
  chooses another service key; `provides=False` disables inherited publication.
  Strict installation checks closed declared cycles before running setup.
- `@tool(description="...")` supplies an explicit model-facing description while
  leaving the method's docstring available for developer documentation. An
  explicit string wins over the docstring, including `""` to suppress it.
  `None` retains the existing `inspect.getdoc` fallback. The tool registry accepts
  the same option, and parameter descriptions continue to use `Field` metadata.
