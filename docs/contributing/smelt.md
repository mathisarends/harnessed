# Smelt policy and adoption feedback

Harnessed pins `smelt-cli` 0.23.0 in the development group. The executable
policy in `smelt.yaml` complements Ruff, ty, runtime tests and the architecture
suite. [Smelt 0.23.0 release](https://github.com/mathisarends/smelt/releases/tag/v0.23.0)

## Architecture policy

Every production module has an explicit architectural role. Strict coverage
rejects newly discovered code outside that policy. Examples and maintainer
scripts have reasoned exclusions: they exercise the SDK or repository tooling,
and remain covered by Ruff, ty, executable-example tests and distribution checks.
Generated `.harnessed/` session/test workspaces and independent agent checkouts
under `.claude/worktrees/` are excluded from this checkout's inventory, including
the YAML filename scan. They contain runtime data or separate repositories, not
this checkout's maintained source or configuration.

The kernel accepts only standard-library dependencies. Model contracts and event
values sit below the execution engine. The engine accepts Pydantic and is cut
into five layers: `state` (session records and live services, tool, prompt, skill
and output declarations, the event codec, registry and stream catalog),
`plugin` (the plugin base), `features` (approvals, child sessions, context
management and the filesystem and shell services), `hooks` (the hook catalog) and `runtime`
(turn orchestration). Smelt checks layer cycles and exact module cycles, not
cycles between packages of one layer, so each engine layer holds packages that
may reference each other only where that is deliberate. Features and adapters
declare their optional imports. Production never imports testing.

Import analysis includes `TYPE_CHECKING` edges and transitive paths. Higher
layers use the public `harnessed.kernel` API, including DI binding plans and
plugin-spec normalization. Kernel implementations retain sibling imports.
`architecture.layers.<layer>.modules` is the source of layer assignments. The
most specific prefix wins, so `harnessed.events` owns the event vocabulary and
the explicit stream and persistence modules belong to `state`. In the same way,
`harnessed.prompts.instructions` is a feature and `harnessed.skills.tools`
belongs to `runtime`, because each is a built-in plugin inside a state package. Relative layer
paths are for layouts with the same layer directories repeated inside features.

The `harnessed.events` initializer exposes the event vocabulary. Event streams
and registration use explicit modules because the terminal event carries the
typed run result, which in turn needs the durable event codec and session state.
The tool package bundles the exported tool types. Its fan-out rule warns when a
consumer reaches into three or more tool modules and prefers the facade for
fully exported names. The internal runtime package has an empty initializer.

The architecture tests additionally enforce relationships that the layer map
does not express: plugin independence and the individual modules permitted to
import provider SDKs, YAML, MCP clients and telemetry. The root SDK directly re-exports application types. Importing any subpackage
loads Pydantic through the SDK root. Optional SDKs remain behind their integrations.

Cycle detection is an error at both **layer** and concrete **module** scope.
Smelt 0.4.0 follows resolved module edges instead of conflating entire child
packages. `type_checking_cycles: ignore` excludes annotation-only edges from cycle
graphs; `type_checking: include` still checks them against all layer and dependency
boundaries. Deferred runtime imports remain part of the module graph. Sibling
aggregation stays disabled because it does not prove a concrete module cycle.

## Source and test conventions

The config declares package APIs under `architecture.packages` and dependency
analysis under `architecture.import_graph`. Smelt enables the checks for each
declared policy. Use `rules` for additional checks, severity changes and
numeric limits. Shared conventions live under `style`, with
package-specific settings under `style.overrides`. Rule selectors use canonical
`family/finding` names.

| Severity | Policy |
| --- | --- |
| Error | Import cycles, foreign private access, unused public surface and source conventions such as explicit enum values, duration units, YAML filenames, named inline calculations, no mutable collection fields in frozen dataclasses, at most twelve private top-level definitions per module, reasons on every tool suppression and no comments or docstrings that only restate a name, and `Error` suffixes in place of `Exception` and `errors` for exception modules. |
| Error | Test quality checks cover private access, patch targets, observable outcomes, bounded waits, awaited mocks, deterministic data and tracked skip reasons. At most three patches per test. Architecture and executable example tests run without mocks. |
| Error (package policy) | `complexity/excess-comprehension-loops` allows one loop and `complexity/excess-constructor-decisions` allows two decisions in `models.pydantic_ai`, `plugins.mcp` and `integrations.sandbox.worker`. |
| Warning | `imports/excess-package-imports`, parameters beyond the third positional one, unused inline suppressions, logger placement, package re-export spelling and re-exports that bypass an immediate subpackage's initializer. |
| Hint | Facade gaps, re-export-only modules, inline generic parameters, attribute depth, method calls on inline constructors, mutation in stateful dataclasses, loop-invariant collections, independent test cases, repeated parameter groups, reflective access to declared attributes, and comprehension and constructor complexity outside the stricter packages. |

Hooks and CI use `--fail-on warning`, so metadata warnings such as unused
suppressions fail too. Optional defaults select a fallback only for `None`;
intentional empty-value behavior must be explicit. Future annotations remain
necessary for deferred names under the supported Python 3.12 minimum.

Public definitions precede implementation helpers. Module dunder assignments
follow those definitions. Only package initializers declare `__all__`; the
single-module public facades (`errors`, `hooks`, `tracing` and the optional integrations)
have a reasoned config exception because their module path is the documented
import, and optional extras cannot be re-exported eagerly from a package. Class initializers and dunders precede public/private methods.
Ordering fixes use `safe-only`. Reflection-sensitive sections require manual
review and behavioral verification. Production names such as `utils` and
`helpers` are forbidden in favor of responsibilities with concrete names.
Module loggers follow the imports. Package facades declare `__all__` with plain
imports for re-exports. Use single-dot imports for re-exports from the facade's
own package and absolute imports from other packages. Smelt enforces the import
style within `harnessed.plugins`, and the architecture suite checks public
re-exports. The SDK root resolves its exports lazily.

`tests.layout: none` retains topic groups, root-level composition tests and
consumer typing contracts without requiring mirrored paths. Use public behavior
for tests wherever practical. Independent reference folds belong in test support;
they are useful oracles, not production API. Async coordination gets local
deadlines even when a test intentionally blocks work until cancellation.

Parameters after the third positional one are keyword-only, including injected
hook dependencies; dunder, `@overload` and `@override` signatures are exempt.
Fixed-shape tuples with three or more or repeated fields become `NamedTuple` or
dataclass records. The public `HookEntry` alias keeps its tuple form with an inline
reason because callers pass plain `(event, callback[, priority])` literals.
`StrEnum` values stay explicit strings so a member rename cannot silently change
a wire value. YAML files use `.yaml`; `.github/workflows/release.yml` keeps its
name because PyPI trusted publishing is registered for it.

The catalog review leaves these rules inactive for the current project.

| Rules | Project policy |
| --- | --- |
| `ARC002`, `ARC006` | The layer map and architecture tests cover plugin independence and internal imports from the SDK. The project has no feature-layer map or standalone composition root. |
| `ARC009`, `ARC010`, `LAY013` | Harnessed is a single uv project. |
| `ARC012` | Strict coverage already requires an architectural assignment for production source. |
| `IMP002` | Layer boundaries and the tool package's fan-out threshold cover import coupling where the expected dependency is known. |
| `LAY002`, `LAY003` | Docstrings describe useful module contracts. Private module names distinguish implementation modules such as the sandbox worker client. |
| `LAY006` | Methods are grouped by lifecycle and protocol. Definition order covers the outer structure. |
| `IDM003` | Approvers, summarizers and responders have named protocol methods. |
| `MOD006`, `MOD007`, `MOD008` | Dataclass options follow ownership and runtime requirements. Plugin configs, provider data, and kernel and SDK exceptions have distinct contracts. |
| `FWK001` through `FWK005` | The project has no Pydantic Settings models, Dishka providers or FastAPI routers. |
| `TST001`, `TST012` | Tests are grouped by behavior, with separate consumer typing contracts, rather than mirrored module paths. |

## Reviewed exceptions

Inline exceptions carry a reason at the reported statement.
The import fan-out exception is described under the architecture policy. Another config exception permits private access only in
`tests/core/session/test_image_cache.py`, whose purpose is to measure byte and
entry limits, eviction and reuse. Public asset behavior remains in separate tests.

The inline exceptions cover the decorator exported by the SDK, subscription
buffer ownership, deterministic lock contention, cgroup enforcement and private
worker transport tests. They preserve important invariants without publishing
implementation details as supported APIs. The remote-image regression exercises
attachments through `Agent.run` and checks the model request instead of calling the private image conversion method. New
exceptions need equally specific evidence.

Use a rule name or family code on the reported statement or its multiline
header. Include the reason after `--`.

```python
async with log._lock:  # smelt: ignore[TST002] -- Force admission contention.
    ...
```

A preceding standalone comment does not suppress the following statement.

## Working loop

```bash
uv run smelt context harnessed.runtime.session --guide
uv run smelt check --changed --base origin/main --format json
uv run smelt check --diff
uv run smelt check --show-hints --fail-on warning
uv run prek run --all-files
```

`context --guide` lists the active rules for a module or planned path without
running the analysis. `check --diff` previews safe fixes without writing;
`--fix` applies them. Add `--unsafe-fixes` or `--suggestions` only to review
edits by hand: they can change evaluation order or every call site.

The local Git hook runs Smelt through prek and always checks the whole project
with the locked tool. CI invokes that same hook. Checking only changed filenames
could miss effects on importers.

When upgrading Smelt, update the version in the schema URL at the top of
`smelt.yaml` to match the CLI pin. Refresh the bundled skill and review the
remaining rules by finding count.

```bash
uv run smelt skill install --force
uv run smelt rules --unconfigured --counts
```

For offline editing, generate a local copy with
`uv run smelt config schema > .smelt.schema.json` and associate it with
`smelt.yaml` in your editor.

## Review after the 0.23.0 upgrade

The declared policies now activate their own checks. Keep the explicit import
rule in the `harnessed.plugins` override so its scope stays local. The existing
checks keep their severities. The following additions are hints.

| Rules | What to review |
| --- | --- |
| `TST014`, `TST015`, `TST016` | Look for repeated test doubles, mocks without a spec and fixtures that shadow shared setup. |
| `TST017`, `TST018` | Pass expected outcomes as parameters when cases share a scenario. Move repeated cleanup into fixtures when the test does not exercise cleanup itself. |
| `TYP009`, `TYP010` | Consider a named record for fixed dictionary keys and reuse an existing enum when a literal union repeats its values. Preserve serialized payloads. |
| `CPX010` | Review long constructor signatures for related options while preserving public keyword arguments. |
| `VIS012` | Check ownership before adding a cross-package re-export. Existing SDK import paths are compatibility commitments. |

[Upstream upgrade guide](https://github.com/mathisarends/smelt/blob/v0.23.0/docs/upgrading.md)

## Review after the 0.20.0 upgrade

The upgrade from 0.18.0 reviews the new rules in 0.19.0 and the expanded
definition-order check in 0.20.0.

| Rule | Severity and repository decision |
| --- | --- |
| `MOD013` `modeling/prefer-error-name` | Error. Use `Error` in place of the `Exception` suffix and `errors` for exception modules. The initial check passed. |
| `VIS011` `visibility/deep-package-reexport` | Warning. Review a facade that bypasses its immediate subpackage for ownership and import cycles. |
| `IDM009` `idioms/redundant-getattr` | Hint. Prefer typed access when the attribute is guaranteed. The three findings in the standalone kernel keep the class-name and empty hook/registration fallbacks for subclasses whose constructors skip `PluginBase.__init__`. |
| `CPX009` `complexity/duplicate-parameter-group` | Hint. The initial group belongs to the public `Session.run`, `submit` and `stream` signatures. Their keyword options and typed overloads are part of the SDK contract. |
| `LAY013` `layout/workspace-layout-convention` | Inactive. It checks package placement in uv workspaces. |

The wider `IDM002` check reports adjacent type guards in JSON freezing, now
expressed as one `match` that preserves case priority and validation. The wider
`LAY004` check places the sandbox worker's abstract operations and the Rules
plugin's public hooks and lifecycle method before their private helpers. The
relative order of both rule hooks is preserved.

A single-rule text check now groups related findings. Use `--verbose` for
per-finding evidence or the existing `concise` and `json` formats for automation.

[Upstream upgrade guide](https://github.com/mathisarends/smelt/blob/v0.20.0/docs/upgrading.md)

## Review after the 0.18.0 upgrade

The upgrade from 0.16.1 reviews 0.17.0 and 0.18.0 together. Checks now run in
the native core and keep no cache, so the `.smelt_cache/` ignore entries are
gone. Configuration format 2, the layer map and every existing rule severity
stay unchanged. The wider wall-clock coverage of `tests/nondeterministic-data`
(TST011) and the stricter `idioms/missing-broad-except-reason` (IDM006) report
nothing new. The three new opt-in rules run as errors:

- `meta/missing-tool-suppression-reason` (MET006) requires a reason for every
  `noqa`, `type: ignore`, `pyright: ignore`, `mypy:` and `pylint: disable`
  comment. The two initial findings gained a reason on the line above: the
  sandbox mount reads its recipe's private service key, and a persistence test
  passes a raw string to reach runtime validation.
- `layout/redundant-comment` (LAY012) rejects comments and docstrings that only
  restate the documented name. It reports nothing today and keeps new comments
  explaining a reason or constraint.
- `tests/missing-skip-reason` (TST013) requires an issue reference for a skip,
  xfail or flaky quarantine and a reason for an environment limit. It reports
  nothing today; the default `tests.skip_reason_pattern` accepts `#123` and links.

[Upstream upgrade guide](https://github.com/mathisarends/smelt/blob/v0.18.0/docs/upgrading.md#0170-to-0180)

## Review after the 0.16.1 upgrade

The 0.16.1 patch release changes only caching, performance and packaging: cold
checks share syntax tree walks, `check`, `check --staged` and `check --changed`
share cached facts, and `check --changed` reads its base revision from Git
objects. Policy, configuration format and report schema are unchanged, so
`smelt.yaml` needs no edits. The first check on the new version repopulates
`.smelt_cache/`. The bundled agent skill is committed under
`.agents/skills/smelt` and refreshed with `uv run smelt skill install --force`
after each Smelt upgrade so its reference matches the pinned version.
[Upstream upgrade guide](https://github.com/mathisarends/smelt/blob/v0.16.1/docs/upgrading.md)

## Review after the 0.16.0 upgrade

The upgrade from 0.14.0 reviews 0.15.0 and 0.16.0 together. Configuration format
2, the layer map and every existing rule severity stay unchanged.

- `style.third_party_reexports` lets `imports/prefer-package-import` (IMP004)
  check imports from the declared optional dependencies. The 13 initial findings
  move PydanticAI message, settings, usage, tool and profile imports and
  `PydanticInvalidForJsonSchema` to the packages' root APIs. Run Smelt after
  `uv sync --locked --all-extras` so it can read every declared package.
- `complexity/inline-constructor-receiver` (CPX008) runs as a design hint. The
  worker client validates requests through one module-level `TypeAdapter`, and
  the skill plugin reuses one JSON decoder instead of building it per call. The
  remaining hints are `Path(...)` normalization, `httpx2.Timeout` serialization,
  settings composition and per-class `TypeAdapter(cls)` validation, where a
  temporary receiver keeps the statement clear.
- `style.navigation.namespace_types` declares `asyncio.subprocess.Process` and
  `fastmcp.Client`. Their pipes and transport are standard SDK API, so CPX001
  no longer reports them. Collaborator navigation inside Harnessed remains a
  visible hint.
- `TYP008` now offers an unsafe PEP 695 fix for the kernel's `Event` base. Do not
  apply it: inferred variance would replace the explicit invariant result type.
- `tests/missing-mirror-test` and `test_access: mirrored` need `tests.layout:
  mirror`; the topic-grouped suite keeps `tests.layout: none`.
- Facade imports no longer produce ARC007 or IMP001 false positives; the check
  reports no unused suppressions after the upgrade.

[Upstream migration guide](https://github.com/mathisarends/smelt/blob/v0.16.0/docs/upgrading.md#015-to-016)

## Review after the 0.14.0 upgrade

- Configuration format 2 makes rule activation explicit and moves numeric
  limits into `rules`. Layer assignments now live on each layer. This removes
  the directory-check exception for the engine's separately named packages.
- The match policy activates the existing type-dispatch rule. Converted chains
  keep branch order, guards and independent checks. `tests/forbidden-mock`
  protects the architecture and executable example suites.
- `LAY011` places both kernel loggers after imports, and `VIS008` standardizes
  package facades on plain imports with their existing `__all__` lists.
- `MOD010` requires named durations and explicit units. Numeric Harnessed
  options and tool arguments use `_seconds` for values measured in seconds.
- `LAY010` identifies the supported `harnessed.hooks` import path. `TYP008`
  identifies the kernel's `Event` base, whose explicit invariant type variable
  fixes the result type. Both stay visible as hints.
- `MET005` flags partial facades on full checks. The events facade owns the
  event vocabulary and leaves stream and persistence imports explicit. Runtime
  and session consumers import implementation modules directly to preserve the
  package import graph. Review new candidates against the owning package's API.
  The public attribute rules keep the class boundary for the existing contracts.

[Upstream migration guide](https://github.com/mathisarends/smelt/blob/v0.14.0/docs/upgrading.md#013-to-014)

## Review after the 0.13.0 upgrade

The migration keeps strict coverage, the existing layer and cycle checks, the
kernel facade, and each package's thresholds. The locked development dependency
also controls the version used by prek and CI.
[Upstream migration guide](https://github.com/mathisarends/smelt/blob/v0.13.0/docs/upgrading.md#012-to-013)

- SMT340 checks awaited values, eager comprehensions and generator reductions used
  directly as call arguments. The two new findings in `sum_usage` are resolved
  by naming the input and output totals before constructing `ModelUsage`.
- SMT339 checks private module symbols and private attributes. Kernel attribute
  cooperation retains its immediate-package boundary with the reason recorded
  beside the override.
- SMT360 now fails checks. The tool argument name map owns a read-only copy and
  the envelope schema cache freezes nested definitions and properties before
  sharing them. A regression test mutates a model-owned schema and verifies
  that later tool registration still uses the declared fields and definitions.
- SMT363 remains a hint outside the stricter packages. Named values and explicit
  loops clarify event registration, shell snapshots, tool selection, compaction
  and image retention where comprehensions previously combined several steps.
- SMT357 combines duration names and inline waits. The initial report contains
  70 duration-name findings and zero inline waits. Two internal constants now
  include seconds in their names. The rule stays advisory because its remaining
  findings cover established timeout parameters and fields, including public and
  protocol contracts. Use named durations for waits and explicit units for new
  internal duration constants.

## Review after the 0.12.0 upgrade

The upgrade from Smelt 0.10.0 reviews all six rules added in 0.11.0 and 0.12.0.
They were tried against the complete checkout, together with 0.11.1's expanded test
import checks. The exact `smelt-cli==0.12.0` development requirement and lockfile
also select the version for prek and CI; neither installs Smelt separately.
Report schema 2, YAML version 1 and the existing architecture contracts remain
unchanged. The [upstream upgrade guide](https://github.com/mathisarends/smelt/blob/v0.12.0/docs/upgrading.md)
describes the activation and inference limits.

| Rule | Decision and evidence |
| --- | --- |
| SMT110 `module-import-fanout` | Not selected. A trial with `structure.max_module_imports: 10` reports 15 modules, including `core.runtime.session` (37 imports), `core.session.session` (24), `core.runtime.stepper` (21) and `agent` (19). These modules wire typed runtime collaborators, value contracts and events from several lower packages. A total-import limit neither establishes a violated boundary nor identifies a coherent replacement facade. In particular, aggregating session/prompt members would introduce the eager import cycles documented above. Keep strict layer/cycle checks, the existing per-package fan-out warning and Ruff's complexity bounds; do not hide dependencies behind a catch-all facade or choose a threshold just above today's maximum. |
| SMT363 `complex-comprehension` | Error at the default one-loop limit in the three split packages; hint elsewhere. The initial trial reports 32 expressions, including simple ordered flattening of message parts, resources and hook declarations. PydanticAI history conversion now builds the call-name index in explicit loops, and content conversion names each branch. Both retain iteration order and validation before image conversion. Other findings remain visible for review without imposing eager collection construction on lazy generators. |
| SMT364 `constructor-logic` | Error at the default two-decision limit in the three split packages; hint elsewhere. PydanticAI construction now names native-model resolution, option validation, generation defaults and model metadata; MCP validates selections before building configuration. Existing value guards remain advisory elsewhere: `AssetRef.__post_init__` has three adjacent invariant guards counted as six decisions because each raise also counts. Ruff continues to enforce function complexity throughout production. |
| SMT365 `cross-module-private-attribute` | Error. All 22 trial findings are cooperation inside `harnessed.kernel`: `Scope`/`PluginHandle` activation and registration, `EventBus` visibility and descriptor storage on `PluginBase`. Configure the documented immediate-package boundary only for the kernel contract. Making those lifecycle mechanisms public would contradict the facade-only kernel API. All other packages retain the module boundary, and higher layers must still call public kernel operations. No findings are suppressed for this rule. |
| SMT366 `comprehension-in-call-argument` | Error. Name all eleven reported collections before their consumers: immutable JSON objects, model tool-call IDs, retained messages/resources, snapshot IDs, envelope fields, telemetry messages and provider tool/settings conversion. Snapshot turn/file ID sets are also reused within the same immutable validation pass. Keep content construction behind the telemetry capture guard and keep awaited image retention sequential. |
| SMT367 `excess-private-definitions` | Error with an explicit global limit of twelve. Split all three initial findings into cohesive packages: PydanticAI adapter/conversion, MCP plugin/transport, and worker protocol models/filesystem/runtime. Initializers retain the existing import paths. Shared operations have module-public names only where another implementation module actually uses them; SDK facades stay small. The optional PydanticAI and MCP dependency boundaries now encompass their respective packages. No threshold override or suppression. |

The full report covers 168 modules with 105 advisory findings, no errors or
warnings and no debt baseline. The new package contracts require the named
implementation modules and enforce the original constructor/comprehension limits.

The worker package contains only standard-library imports. `sandbox.bundle`
captures its source modules in dependency order and builds a self-contained
start script for Docker and Bubblewrap. The script loads the supplied modules
into an in-memory package with an empty search path; worker imports cannot come
from the workspace or a writable temporary directory. Docker captures the script
once at startup and reuses it for requests; Bubblewrap serves requests in one
process. The protocol remains version 1. Subprocess regressions run the bundle
with `-I -S`, hostile workspace modules and an injected `PYTHONPATH`, testing
both one-shot replies and persistent readiness/replies. The installed-wheel
smoke check also executes the bundled worker outside the checkout.

The expanded test checks expose two real package-import findings: `Spill` and
`LatestObservationOnly` now use the existing `harnessed.plugins` facade. The SDK removed the function plugin decorator and its
associated import exceptions. A local exception
allows the DI regression test to patch `kernel.di.get_type_hints`: proving that
dispatch does not repeat reflection requires observing that implementation
boundary. None of these exceptions grants private module access to production.

## Review after the 0.10.0 upgrade

The upgrade from 0.8.0 reviews all thirteen rules added in 0.9.0 and both rules
added in 0.10.0. Report schema 2, YAML version 1 and the default rule set are
unchanged. The exact development pin in `pyproject.toml` and `uv.lock` also
controls prek and CI; neither has an independent Smelt installation.

| Rule | Decision and evidence |
| --- | --- |
| SMT348 `missing-interface-docstring` | Error. Documented 55 placeholder methods with their behavioral, ownership or typing contract rather than repeating their signatures. |
| SMT349 `stateful-dataclass` | Hint. `InterruptedActivity` deliberately folds ordered events into mutable recovery state before producing repair records; it is not an immutable value. Review new stateful records against their owner. |
| SMT350 `missing-broad-except-reason` | Error. Added reasons at 20 exception boundaries: arbitrary application callbacks, model/plugin failures, durable results and cancellation-safe cleanup. The handlers keep their exception behavior. |
| SMT351 `missing-dataclass-option` | Not selected. Frozen configuration, mutable event-fold state, identity-based listeners and records using `cached_property` need different options. A package-wide `frozen`, `slots` or `kw_only` requirement would conflate those contracts; no uniform option policy is claimed. |
| SMT352 `duplicate-function` | Error. No initial findings; shared implementations must have one owner that both callers may import. |
| SMT353 `prefer-project-base-class` | Not selected. `PluginConfig` is the base for plugin configuration, not all Pydantic models. Wire replies, skill manifests and other payloads use their own validation policies; a package-wide `BaseModel` replacement would impose unrelated config semantics. |
| SMT354 `prefer-domain-exception` | Not selected. The standalone kernel owns its errors independently of core's `HarnessedError`. Argument/schema validation and filesystem operations also intentionally expose built-in exceptions. A blanket domain hierarchy would erase that distinction; allowing all those built-ins would add little enforcement. |
| SMT355 `duplicate-class-name` | Error. No initial findings; public class identities should be distinct within their owning package. |
| SMT356 `duplicate-narrowing-assert` | Error. No initial findings; repeated lifecycle narrowings should lead to a required constructor value or one checked property. |
| SMT357 `missing-duration-unit` | Not selected. The trial reports 67 declarations, largely `timeout`, `tool_timeout` and their protocol implementations. These follow the asyncio convention of seconds. Preserve that consistent API vocabulary and document seconds at the contract instead of imposing suffixes everywhere. Values in other units already use explicit names such as `delay_seconds` and `modified_ns`. |
| SMT358 `prefer-named-duration` | Error. No initial findings; named constants clarify nonzero wait durations without renaming timeout APIs. |
| SMT359 `nested-conditional-expression` | Error. Replaced 16 nested expressions with explicit branches or matches, preserving branch priority and lazy evaluation. |
| SMT360 `mutable-field-in-frozen-dataclass` | Hint. The three findings are `ToolArguments.names` and the cached `_EnvelopeSchema.properties` / `definitions` dictionaries. They are schema-builder data, where frozen binds the fields without promising deep immutability. Keep ownership review visible; changing annotations to `Mapping` alone would provide no isolation. |
| SMT361 `parallel-record-fields` | Error. Replaced `EnvelopeLayout`'s model/field/policy tuples with one sequence of named bindings. Construction, splitting and tool inspection now read the same record; mixed strict/drop policies and leading/trailing positions have behavioral regression coverage. |
| SMT362 `loop-invariant-collection` | Hint. No initial findings in the rule's conservative inference scope. Review any future hoist for guards, empty loops and exception timing. Pydantic/Annotated snapshots are outside this version's inference; a clean report is not a performance proof. |

The four initial ownership findings remain visible hints, with no new inline
suppression or debt. The existing deep-navigation hints retain the lifecycle
reasoning below. The upgrade changes no public SDK imports, timeout parameter
names, exception types or persisted formats.

## Review after the 0.8.0 upgrade

Smelt 0.5.0 to 0.8.0 added opt-in reviews; the adopted ones run as errors.
The upgrade made shared private helpers module-public (`validate_event`,
`activation_tool`, `prepare_input`, `MemoryAssets`, `SessionImages`,
`annotation_dependency`, `PluginRuntime`), removed `__all__` from internal modules,
privatized 17 internal data attributes, named awaited results and anonymous tuple
records, made excess positional parameters keyword-only and renamed
`core.prompt.system_prompt` to `core.prompt.system`. The journal extension
discriminator uses `JournalRecordKind.EXTENSION`.

Three exceptions remain inline: `PluginBase` keeps its suffix as a stable kernel
facade export that core `Plugin` extends, `Agent.plugin_validation` is a public
setting checked by the typing contract, and `HookEntry` keeps its tuple literal.

## Feedback from this adoption

### What helped

- Structured locations and replacement suggestions made scattered kernel/tool
  imports straightforward to consolidate. The kernel contract now prevents
  renewed coupling to its implementation modules.
- Source rules exposed internal methods with public names, a redundant static
  property-forwarding helper, unused wrappers and an obsolete second compaction
  input format. Removing those reduced API surface and duplicate paths.
- Public-first ordering made interfaces easier to find. Conservative autofix
  boundaries clearly separated automatic movement from sections requiring review.
- Test rules identified 50 unbounded wait findings. Local deadlines now turn
  missing release/cancellation into a bounded failure. Outcome checks also led to
  independently collected enum cases, explicit callback evidence and nonempty
  collection checks.
- Private-access findings prompted provider tests through the public model
  adapter, compaction tests through its manager, worker tests through the JSON
  response boundary, skill IO probes at the file boundary and a separate cache
  invariant test module. The reference turn fold moved into test support.
- Strict coverage and transitive paths make the intended architecture reviewable
  before edits and repeatable in CI, without adding Smelt to runtime dependencies.

### Review after the 0.4.0 upgrade

The upgrade enables exact module cycle detection and rejects implicit truthiness
defaults. Each optional-default finding is reviewed before rewriting; the model adapter
continues to reject a supplied zero context window before choosing its profile
default. Empty plugin names deliberately retain the class
name fallback through an explicit condition.

`deep-object-navigation` is an advisory design review, not a correctness proof.
The initial 19 findings cover session-owned log/approval/registry/image services,
shared kernel scope/runtime state, subprocess pipes and process-protocol buffers.
These paths preserve the owning object's lifecycle and current state. Creating
forwarding methods or cached aliases solely to silence them would not establish a
better boundary. Keep these hints visible for changes that alter those ownership
contracts, and review new findings on their merits.

The 0.12.0 release review covers 31 findings, including the child-session driver
and routed approvals. Parent log writes and flushes preserve the parent's durable
relationship records; child inbox steering uses atomic run admission. Runtime
control and approval services retain their owning session's lifecycle. These
paths remain within core runtime ownership and do not expose private kernel
registration state to higher layers. They remain advisory hints without new
suppressions.

Smelt 0.4.0 recognizes the guarded lazy SDK export table for member analysis.
General import-style enforcement still prefers
relative imports into child packages; Ruff retains the exact parent-relative ban
without changing cross-package ownership conventions.

These observations concern this repository and Smelt 0.4.0. They are feedback,
not new requirements imposed on downstream SDK users. Reports are local tooling
artifacts; no upstream issue or external message is created by these checks.
