# Repository guidance

## Annotations and documentation

Leave `README.md` unchanged unless the user explicitly requests a README edit.
This applies to release preparation, documentation updates and automated formatting.

Write guides, concepts and references for the current SDK. Show the supported
API directly and keep examples concise. Put release history, comparisons with
previous APIs and migration steps in `CHANGELOG.md` only. Group the steps once
per release instead of repeating a breaking-change label on each item. Keep
`docs/releases.md` focused on the compatibility policy and the session guide
on the formats the SDK reads and writes. Keep proposals in the roadmap.

Use `from __future__ import annotations` only when a module needs deferred names,
such as forward references or types imported under `TYPE_CHECKING`. Python 3.12+
already supports the native generic syntax; that alone needs no future import.
Prefer `Self` for constructors returning the current class. Only Protocols and
abstract methods carry docstrings; the guides and reference document public
behavior. Text the model reads, such as a schema description, is explicit data.

## Imports

Use absolute `harnessed` imports when crossing package boundaries. Parent-relative
imports (`from ..` and `from ...`, including deeper forms) are not allowed.
Use single-dot relative imports for re-exports from the same package.

```python
from harnessed.kernel import Scope, Inject, hook
from harnessed.shell import LocalShell, ProcResult, ShellBackend
```

Consumer-facing code, meaning examples, documentation snippets and applications,
imports the plugin authoring names from the SDK root: `Plugin`, `PluginScope`,
`PluginState`, `Service`, `Instructions`, `SystemPrompt`, `Skill`, `SkillSource`,
`ToolError`, `hook`, `needs`, `observes`, `Inject` and `tool`. Hook points and `Next` come from
`harnessed.hooks`. `harnessed.kernel` remains the home of the container and of
the bases for custom hook types, such as `Scope`, `Key`, `Waterfall`, `Bail` and
`Emit`. Each public name has one documented import home; do not re-export a root
name from a second feature facade.

Plugin implementations inside `harnessed` must use the public `harnessed.kernel` facade
for kernel APIs, such as `Scope`, `Inject`, and `hook`. Do not import
these through `harnessed.kernel.scope`, `.di`, or `.plugin`. Keep the facade's
exports in `harnessed/kernel/__init__.py` stable when reorganizing kernel internals.
The deliberate container rename to `Scope`/`ScopeClosed` is an accepted exception;
do not add compatibility aliases in the kernel or root facade.
Kernel implementation modules may use sibling imports to avoid import cycles.

Keep imports pointed at their owning layer. From lowest to highest, the layers
are the standard-library-only `kernel`, model contracts and errors, the event
vocabulary, the execution engine, optional features, and the application SDK.
The engine has layers of its own, from lowest to highest: session state
(`sessions`, `tools`, `prompts`, `skills`, `output` and the event registry
and stream modules), the plugin base in `harnessed/plugin.py`, the built-in
features (`approvals`, `children`, `context`, `filesystem`, `shell`), the hook catalog in
`harnessed/hooks.py` and the `runtime` that drives turns. `sessions` and `tools`
share a layer because they reference each other in annotations only. A lower
layer that needs a service of a higher one declares a Protocol for what it uses,
as `SessionContext.approvals` and `ChildSessionFactory` do. Each domain defines
its hook points beside its types (`sessions/hooks.py`, `tools/hooks.py`,
`models/hooks.py`, `approvals/hooks.py`, the compaction modules);
`harnessed/hooks.py` defines the agent loop's own and catalogs all of them.
Modules above the hooks layer import public hook points from `harnessed.hooks`.
Session read models live in `sessions/projections/`; the live session services
they back (`SessionControl`, `SessionInbox`) live in `sessions/`. Features never
import another plugin.
Only `models/pydantic_ai/` imports PydanticAI; only `skills/files.py` imports
YAML. Internal modules import their owning layer, not the root facade.

`harnessed.experimental` holds features outside the compatibility policy in
`docs/releases.md`, including `Extensions` and `Installables`. It imports the engine and lower
layers only, and no other SDK module imports it. Do not re-export its names from
`harnessed.plugins` or the root; moving a feature out is a deliberate API change.

Follow `docs/reference/sdk.md`, the topic guides and the executable `smelt.yaml`
policy. Its rationale lives in `docs/contributing/smelt.md`.
Future scope belongs in `docs/contributing/roadmap.md`; those proposals are not
implemented API contracts. Subagents use isolated, parent-owned child sessions
through a runtime factory protocol. MCP and OTel are explicit optional integrations
with their own dependency extras.
Do not restore `core`, `services`, `seams`, `adapters`, `app`, `llms` or
`presets`, or add native provider clients except in `integrations/openai_live/`.
Import exported model, event, session
and tool types through their package facades. Import internal symbols from
their canonical modules. Keep stream and persistence APIs outside the event
vocabulary in `harnessed.events.stream` and `harnessed.events.registry`.
Service types live with sessions, prompts,
tools or the feature they extend. Applications inspect tools via `session.tools`.

Ruff enforces the parent-relative import rule with `TID252` and
`ban-relative-imports = "parents"`. Run `uv run ruff check .` before committing;
the same rule also runs through prek and CI.

Keep functions within Ruff's complexity limits (`C90` at 12, `PLR0911`,
`PLR0912`, `PLR0915`). Split long orchestration into named steps on its owner
instead of raising a limit or adding a suppression. Pass boolean options by
keyword (`FBT`), remove unused parameters unless a protocol or `@override`
requires them (`ARG`), and reach another object's private state only through
its public operations (`SLF001`); the kernel's cooperating classes are exempt.

Keep production imports at module scope. Ruff enforces `PLC0415`; the explicit
exceptions are `models/pydantic_ai/` (optional SDK) and `skills/files.py`
(optional YAML), which delay their extra's imports. Test-local
imports used for optional integration and import-failure tests are also exempt.
Do not add local imports to work around dependency cycles; move shared types or
change the dependency direction instead.

## Python style and boundaries

Keep public and cross-module signatures fully annotated, including return values
and collection element types. Contain `Any` and reflection at genuinely dynamic
boundaries such as schema construction and heterogeneous registries. Do not use
`Any`, `getattr`, or casts to hide a missing domain contract.

Prefer `StrEnum` for closed domain choices, states, outcomes and policies. Event
and message discriminators retain a concrete `Literal[Enum.MEMBER]` so unions
remain discriminated. Custom plugins may define their own discriminator enums.
Use stable dot-separated event tags, such as `assistant.message`, `tool.progress`
and `step.ended`. JSON-schema keys remain ordinary strings.

`Agent` is the only public way to open a session. It translates its arguments into
a plugin list and hands it to the internal `AgentDefinition` in
`harnessed/runtime/definition.py`, which mounts the list in a fresh scope per
session. Do not export that class or add a second entry point. Give a new `Agent`
argument its behavior as a plugin in a slot; do not install services from `Agent`.
The model, system prompt, approvals, context policy and loop fill the `model`,
`prompt`, `approvals`, `context` and `loop` slots. The application owns resources
that sessions share and lists them as `Service` values. The session log, tool registry and
system prompt store are the fixed vocabulary; keep them out of the list. The token counter and the skill
tools are listed plugins that `Agent` places: `TokenEstimates` and `SkillTools` in the `skill_tools`
slot. Declare `needs(TokenCounter)` on a plugin that counts tokens instead of reading the counter lazily.

A loop subclasses `Loop` and drives a turn through `ActiveTurn` alone. `ReActLoop`
uses no other runtime module, which `tests/test_architecture.py` checks. Add what
a loop needs as an `ActiveTurn` operation that writes the turn's records itself;
do not hand a loop the session log. The session reads the loop once per turn.

The plugin in the `context` slot subclasses `ContextStrategy`. The step runner
and `session.compact()` reach history reduction only through its `prepare`,
`recover` and `compact` operations; do not call `CompactionManager` from the
runtime. Without a strategy nothing is compacted.

Plugins inherit the small `Plugin` base and declare Python tools as `@tool` methods.
Schema-defined remote tools use `ToolRegistry.register_external()` as an explicit
integration boundary, with validation in the owning integration.
Use module-level configuration models. Class-level `needs=` and `slot=` metadata
are supported; do not introduce a second decorator-based plugin class system.
A workspace plugin (`LocalWorkspace`, `CustomWorkspace`, a sandbox) decides where
work happens; the `Filesystem` and `Shell` plugins decide what the model may do
there and never supply a backend themselves. `FilesystemBackend` and `ShellBackend`
are the service protocols between them, in `harnessed.filesystem` and
`harnessed.shell` with `LocalFilesystem` and `LocalShell`. Extend one of these
plugins with a constructor option and `@tool(when=...)`, not with a second plugin.
`harnessed.plugins` exports what an application lists in `plugins=` and the action
keys and helpers that configure it; it does not re-export domain types.

Place `logger = logging.getLogger(__name__)` immediately after the imports.
Write independent attribute assignments on separate lines. Only package initializers and the
single-module public facades listed in `smelt.yaml` declare `__all__`, at the
bottom. Single-dot sibling imports remain preferred within a package;
cross-package imports stay absolute.

Give a helper shared across modules a public name instead of importing a private
`_name`; keep it out of facades when it is internal. Parameters beyond the third
positional one are keyword-only. Name fixed-shape records with a `NamedTuple` or
dataclass instead of `tuple[...]` types with three or more or repeated fields.
Bind awaited results to a local before passing them to another call. `StrEnum`
values are explicit strings, and private literal class constants live at module
scope.

Keep lifecycle ownership behind public kernel operations. Higher layers must not
call private Scope lifecycle checks or inspect private registration state.
Stateful turn and step orchestration belongs to typed runtime components, not
free functions receiving a Session as a pseudo-`self` argument.

Sessions store state, never events: messages written once and one replaced
`SessionCheckpoint`. Stored documents carry no version and have no upcasters.
Reading ignores unknown fields, so give every new stored field a default and
never change the meaning of an existing one; add a new field instead. Message
documents must stay readable. Put progress that a lost turn can do without in
the checkpoint, which may be dropped when it cannot be read. Store records
from `sessions/records.py` instead of event classes, so the event vocabulary can
change without changing stored documents. Every commit of a
session must reopen with the conversation it had, which
`tests/core/session/test_storage.py` checks.

Normalize plugin prompt metadata into typed `PromptContribution` values at the
agent boundary. `PromptComposition` renders these contributions. Tool scheduling
captures one `PreparedToolCall`; it must not silently follow replaced bindings.

Use `Scope.register()` for owned registrations and `RegistrationState.active`
for visibility; do not inspect private Scope state from higher layers. Public
event classes use full names ending in `Event`. The domain vocabulary is
exported by `harnessed.events` and stream completion by `harnessed.events.stream`.
Feature/model facades and the SDK root use plain imports and explicit `__all__`.

Output restoration finds the registered output type by its key, the module and
qualified name of the type. A stored JSON Schema never loads code or selects a
validator; the type registered now decides validation.

## Architecture and convention checks

`smelt.yaml` is the executable policy and `uv.lock` pins Smelt CLI 0.30.0.
Layer assignments live in `architecture.layers.<layer>.modules`, and package APIs
live under `architecture.packages`. Declared policies activate their checks.
Use `rules` for additional checks, severity changes and limits.
Shared conventions live under `style` and package exceptions under `overrides`.
Use full `family/finding` rule names in configuration, `--select` and inline
suppressions. An inline suppression names one rule and needs a reason.
Reserve a dependency for its owning module under `architecture.importers` and
list entry points that must import without an extra under
`architecture.optional_imports`.
Before editing, run `uv run smelt context <module-or-path> --guide` to inspect its
role and the active rules for writing it. Preview machine-readable repairs with
`uv run smelt check --diff`; review `--unsafe-fixes` and `--suggestions` by hand.
After editing, run `uv run smelt check --changed --base origin/main --format json`.
After upgrading Smelt, update the schema URL in `smelt.yaml`, refresh the bundled
skill and review `uv run smelt rules --unconfigured --counts`.
Before finishing, run `uv run smelt check --show-hints --fail-on warning`,
`uv run ruff check .`, `uv run ruff format --check .`,
`uv run pylint harnessed examples scripts`, `uv run ty check --error-on-warning`
and the relevant tests. Prek and CI run the same static checks. Smelt also checks
concrete runtime module cycles; annotation imports still count for boundaries.
Unnecessary future imports and implicit truthiness defaults are errors. Write no
comments: names, types and tests carry the intent. Give every `noqa`,
`type: ignore`, `pylint: disable` and Smelt suppression its reason inline after
` -- `. Skip, xfail and flaky markers reference an issue;
a conditional environment skip names its limit. Call a collaborator's own
operations instead of reaching through its attributes.
Document placeholder Protocol/abstract methods. A broad exception handler raises
again, logs the traceback or names its reason in `# noqa: BLE001 -- reason`.
Expand nested conditional expressions into explicit branches while
preserving evaluation order. Duplicate functions, class names and repeated
attribute-narrowing assertions are errors. Use named durations for waits and
include units in numeric duration constants, fields and parameters.
Store related envelope metadata as named records instead of parallel sequences.
Only a stateful owner mutates its dataclass fields.
Frozen dataclasses with shared collections must own a read-only snapshot.
Hoist loop-invariant collections without changing guards, empty-loop
behavior or the timing of evaluation.
Name awaited results, eager comprehensions and built-in reductions of generators
before passing them to calls. Smelt checks private
member access across module boundaries; only cooperating kernel implementations
share an immediate-package boundary. Modules contain at most twelve private
top-level definitions; split cohesive responsibilities into packages while keeping
facades small. Comprehensions have one loop; extract cohesive steps while
preserving generator laziness. The PydanticAI, MCP and worker packages allow at
most two constructor decisions. Elsewhere, review that hint for cohesive
extraction, preserving constructor validation and optional-import boundaries.

Fix errors in code; do not introduce a debt baseline. Review warnings in context,
especially public APIs that static usage analysis cannot see. Keep direct kernel
dependencies within the standard library. A necessary exception must
name its specific invariant beside the code (`# smelt: ignore[tests/private-access] -- reason`)
or in a narrowly scoped, reasoned config entry. Do not expose helpers just to
satisfy tests. Keep independent test oracles in test support, and use local
deadlines for async coordination. `tests.layout: none` permits the existing topic
groups and consumer typing contracts; it does not require moving tests.

See `docs/contributing/smelt.md` for rule selection, limitations and adoption feedback.
