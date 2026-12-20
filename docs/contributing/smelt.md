# Smelt policy and review guidance

Harnessed pins `smelt-cli` 0.30.0 in the development group. The executable
policy in `smelt.yaml` complements Ruff, ty, runtime tests and the architecture
suite. [Smelt 0.30.0 release](https://github.com/mathisarends/smelt/releases/tag/v0.30.0)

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
and output declarations, the event registry and stream catalog),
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
the explicit stream and registry modules belong to `state`. In the same way,
`harnessed.prompts.instructions` is a feature and `harnessed.skills.tools`
belongs to `runtime`, because each is a built-in plugin inside a state package. Relative layer
paths are for layouts with the same layer directories repeated inside features.

The `harnessed.events` initializer exposes the event vocabulary. Event streams
and registration use explicit modules because the terminal event carries the
typed run result, which in turn needs the catalog of recorded events and session state.
The tool package bundles the exported tool types. Its fan-out rule warns when a
consumer reaches into three or more tool modules and prefers the facade for
fully exported names. The internal runtime package has an empty initializer.

`default_third_party: deny` makes each layer list the third-party packages it
may use. A layer's third-party allowlist covers transitive use, so it cannot say which
module of the layer may import a dependency. `architecture.importers` names that
owner for PydanticAI, YAML, the MCP client packages, OpenTelemetry and
genai-prices. It also reserves `harnessed.runtime.session` for the composition
modules and integrations, so hooks, features and runtime components depend on
narrow session services. Function-local and `TYPE_CHECKING` imports count. Add an importer only
when ownership changes, and update the reason with it.

`architecture.optional_imports` lists the entry points that import without each
extra. Smelt follows their unconditional imports and re-exports. It does not see
implicit parent packages or calls, so the subprocess tests and
`scripts/check_wheel.py` still prove that a plain import leaves the extras
unloaded. Add an entry point here when it must work without an extra.

`architecture.features` makes every module and package under `harnessed.plugins`
a feature, so a plugin that imports another plugin or the `harnessed.plugins`
facade fails `architecture/cross-feature-import`. The architecture tests enforce
what the policy cannot express, such as an event vocabulary without runtime imports.
The root SDK directly re-exports application types. Importing any subpackage
loads Pydantic through the SDK root. Optional SDKs remain behind their integrations.

Cycle detection is an error at both **layer** and concrete **module** scope.
Smelt follows resolved module edges. `type_checking_cycles: ignore` excludes annotation-only edges from cycle
graphs; `type_checking: include` still checks them against all layer and dependency
boundaries. Deferred runtime imports remain part of the module graph. Sibling
aggregation stays disabled because it does not prove a concrete module cycle.

## Source and test conventions

The config declares package APIs under `architecture.packages` and dependency
analysis under `architecture.import_graph`. Smelt enables the checks for each
declared policy. Use `rules` for additional checks, severity changes and
numeric limits. Shared conventions live under `style`, with
package-specific settings under `overrides`. Rule selectors use full
`family/finding` names.

| Severity | Policy |
| --- | --- |
| Error | Architecture: import cycles, cross-feature imports, unclassified or uncovered modules, unused allowances and suppressions, rules missing their policy, package import fan-out, deep re-exports, re-export-only modules, re-export spelling and foreign private access. |
| Error | Source: comments, docstrings outside Protocols and abstract methods, unused definitions and public surface, definition order, logger placement, explicit enum values, duration units, YAML filenames, named inline calculations, inline generic parameters, no conditional `**` in dictionary literals, declared keywords in place of `**kwargs`, at most three positional parameters, at most twelve private top-level definitions per module, reasons on every tool suppression, and `Error` suffixes in place of `Exception` and `errors` for exception modules. |
| Error | Design: attribute depth, one loop per comprehension, generator expressions unpacked into call arguments, method calls on inline constructors, field mutation outside stateful dataclasses, mutable fields in frozen dataclasses, loop-invariant collections, reflective access to declared attributes, anonymous tuple and dictionary records, dictionaries of `Any` or `object` as return types and record fields, literal unions that repeat an enum and secrets typed as plain strings. |
| Error | Tests: private access, patch targets, stubbed subjects, echoed expectations, observable outcomes, bounded waits, real-time sleeps, assertions on measured run time, awaited mocks, deterministic data, tracked skip reasons, independent case loops, bundled exception cases, unnamed container cases, single-value parametrization, membership checks that hide the compared values, duplicate test doubles, mock specs, fixture shadowing and cleanup repeated across a module. At most three patches per test. Architecture and executable example tests run without mocks. |
| Error | Conditions have at most five terms and one switch between `and` and `or` per path. Use `if` and `else` for two alternative final calls. Early guard returns are fine. |
| Error | Name lookup tables embedded in expressions and numeric factors repeated across functions. |
| Error | Keep `AGENTS.md` within 2300 words including imported instructions. Limit each `.agents/skills/*/SKILL.md` to 500 words and `docs/index.md` to 400. |
| Error (package policy) | `complexity/excess-constructor-decisions` allows two decisions in `models.pydantic_ai`, `plugins.mcp` and `integrations.sandbox.worker`. |
| Hint | Facade gaps, foreign re-exports, long constructor signatures, constructor decisions outside the stricter packages, repeated parameter groups and test branches or expected values that depend on parameters. |

Hooks and CI use `--fail-on warning`. Optional defaults select a fallback only for `None`;
intentional empty-value behavior must be explicit. Future annotations remain
necessary for deferred names under the supported Python 3.12 minimum.

Place uppercase literal constants after imports and the module logger, before
public definitions and implementation helpers. Keep initialization dependencies
intact. Module dunder assignments follow those definitions. Only package initializers declare `__all__`; the
single-module public facades (`errors`, `hooks`, `tracing` and the optional integrations)
have a reasoned config exception because their module path is the documented
import, and optional extras cannot be re-exported eagerly from a package. Class initializers and dunders precede public/private methods.
Ordering fixes use `safe-only`. Reflection-sensitive sections require manual
review and behavioral verification. Production names such as `utils` and
`helpers` are forbidden in favor of responsibilities with concrete names.
Bind module loggers as `logger = logging.getLogger(__name__)` after the imports.
Package facades declare `__all__` with plain
imports for re-exports. Use single-dot imports for re-exports from the facade's
own package and absolute imports from other packages. Smelt enforces the import
style within `harnessed.plugins`, and the architecture suite checks public
re-exports. The SDK root uses plain imports and an explicit `__all__`.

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

A dictionary with a fixed shape becomes a record: a dataclass, a Pydantic model
or, for a JSON document built as a literal, a `TypedDict`. JSON whose keys
someone else decides, such as tool arguments, JSON Schema, provider options,
plugin values and skill metadata, is typed as `JSONMapping` or
`Mapping[str, JSONValue]`. Both stay `Any` for the type checker, so readers keep
direct access, and their validators freeze the values at runtime.

Store fields with the same key and lifetime in one record. For example, a named
plugin mount owns both the handle and the events released on unmount.
Name shared string keys by the identifier they represent. When only the names
matter, pass the keys alone. Decode repeated fixed-key lookups into a record.

Use a shared `StrEnum` for project-owned string choices used across modules
or repeated in dispatch. Narrow private parameters to their supported values.
Keep protocol spellings and serialized values stable.

Name each container case with `pytest.param(..., id=...)`, so a failure reports
the scenario instead of a row number. Give every expected exception its own case
or test: the first block that stops raising would hide the ones after it. Pass a
differing expectation beside its input. Check membership as
`"text" in [message.text for message in messages]`, which shows the observed
values on failure.

Tests wait for an event, a future or an injected clock instead of sleeping.
A `while` loop around `asyncio.sleep(0)` needs a deadline around it, because it
never ends when the awaited work fails first.
`tests/_clock.py` advances the event loop's clock for deadlines and budgets.

The catalog review leaves these rules inactive for the current project.

| Rules | Project policy |
| --- | --- |
| `architecture/composition-root-leak` | The layer map covers internal imports from the SDK. The project has no standalone composition root. |
| `architecture/member-boundary`, `architecture/undeclared-member-dependency`, `layout/workspace-layout-convention` | Harnessed is a single uv project. |
| `api/forbidden-symbol-import` | Every consumer of a facade may use all of its exports. |
| `complexity/excess-module-imports` | Layer boundaries and the tool package's fan-out threshold cover import coupling where the expected dependency is known. `harnessed.runtime.session` composes the services of a session. |
| `style.private_modules` | Private module names distinguish implementation modules such as the sandbox worker client. |
| `layout/callee-before-caller` | Methods are grouped by lifecycle and protocol. Definition order covers the outer structure. |
| `idioms/prefer-callable-instance` | Approvers, summarizers and responders have named protocol methods. |
| `modeling/missing-dataclass-option`, `modeling/prefer-project-base-class`, `modeling/prefer-domain-exception` | Dataclass options follow ownership and runtime requirements. Plugin configs, provider data, and kernel and SDK exceptions have distinct contracts. |
| `pydantic/prefer-model` | The sandbox worker uses only the standard library. Its JSON documents and the OpenInference trace messages require mappings. Smelt already recognizes `Unpack[RunOptions]` as a keyword argument contract. |
| `pydantic/forbidden-settings-default` | The project has no Pydantic Settings models. |
| `project/*` rules under `extensions` | Comments are forbidden altogether, and layers, importers and the architecture tests cover the remaining project conventions. The rule syntax is still experimental. |
| `tests/misplaced-test` | Tests are grouped by behavior, with separate consumer typing contracts, rather than mirrored module paths. |

## Comments and docstrings

`style.comments: forbid` reports every comment as `layout/forbidden-comment`.
Names, types, tests and this policy carry what a comment would. Tool directives
(`noqa`, `type: ignore`, `pylint: disable` and Smelt suppressions) stay and give
their reason inline after ` -- `; a Smelt suppression cannot hide a forbidden
comment. A broad `except Exception` raises again, logs the traceback or names its
reason in `# noqa: BLE001 -- reason`, which Ruff checks.

Only interfaces carry docstrings: a Protocol with its members and an abstract
class with its abstract methods state the contract their implementations
fulfil. Modules, implementations and tests have none; the guides and the SDK
reference document public behavior. Text the model reads is explicit data, such as
`@tool(description=...)`, `Field(description=...)` or the schema description in
`ReviewAssessment.model_config`, never a docstring. The tools in
`tests/core/tools/test_registry.py` keep their docstrings to prove that none
reaches the model as a tool description.

## Reviewed exceptions

Inline exceptions carry a reason at the reported statement.
The import fan-out exception is described under the architecture policy. Another config exception permits private access only in
`tests/core/session/test_image_cache.py`, whose purpose is to measure byte and
entry limits, eviction and reuse. Public asset behavior remains in separate tests.

The inline exceptions cover the decorator exported by the SDK, plugins that skip
the base initializer, the invariant result type of kernel events, subscription
buffer ownership, deterministic lock contention, cgroup enforcement, POSIX-only
worker file walks and private worker transport tests. Reflection keeps untyped
dictionaries where Python's object model decides the keys: a class namespace,
the resolved annotations of a callable, the keyword arguments of a plugin
factory and the validated keywords bound to a tool's signature. Two tests of
real process trees sleep, because a stopped descendant signals nothing to await;
they check that its heartbeat file stays unchanged. `call` and `assert_tool_called` in `harnessed.testing`
accept open keywords because the scripted tool names them. These exceptions
preserve important invariants without publishing implementation details as
supported APIs. The remote-image regression exercises
attachments through `Agent.run` and checks the model request instead of calling the private image conversion method. New
exceptions need equally specific evidence.

Name one full `family/finding` rule on the reported statement or its multiline
header. Include the reason after `--`; without it the finding stays visible.
When the statement has no room for the reason, `ignore-next` on the line above
suppresses the next statement.

```python
async with log._lock:  # smelt: ignore[tests/private-access] -- Force admission contention.
    ...

# smelt: ignore-next[idioms/redundant-getattr] -- Subclasses may skip __init__.
name = getattr(self, "name", type(self).__name__)
```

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
`smelt.yaml` to match the CLI pin. If the release changes the configuration
format, preview `smelt config migrate` first. Refresh the bundled skill and
review the remaining rules by finding count.

```bash
uv run smelt config migrate
uv run smelt skill install --force
uv run smelt rules --unconfigured --counts
```

For offline editing, generate a local copy with
`uv run smelt config schema > .smelt.schema.json` and associate it with
`smelt.yaml` in your editor.

## Resolve design findings

Check each finding against the behavior its owner must preserve. Keep the
public API stable when a suggested change would affect callers.

| Rules | How to resolve |
| --- | --- |
| `complexity/excess-attribute-depth` | Give the collaborator an operation for what the caller needs. Session control, parent logs and child inboxes have distinct lifetimes, so check ownership before moving state. |
| `complexity/excess-comprehension-steps`, `complexity/excess-constructor-decisions` | Extract cohesive work while preserving generator laziness, constructor validation and optional imports. |
| `modeling/dataclass-field-mutation`, `modeling/mutable-field-in-frozen-dataclass` | Distinguish a stateful owner from an immutable snapshot. Copy shared collections into read-only values for snapshots. |
| `idioms/loop-invariant-collection`, `idioms/redundant-getattr` | Preserve guards and empty-loop behavior when moving calculations. Use direct attribute access for guaranteed fields. |
| `idioms/inline-dict-lookup` | Name a stable lookup table. Keep per-call decisions such as checking a process exit code outside the table and preserve missing-key behavior. |
| `complexity/repeated-numeric-factor` | Share a constant when calculations use the same conversion. For example, Docker and Bubblewrap use 1,048,576 bytes per MiB for workspace limits. |
| `modeling/anonymous-dict-return`, `modeling/anonymous-tuple-record`, `typing/literal-duplicates-enum` | Name fixed dictionary keys and tuple fields with a record and reuse an existing enum when a literal union repeats its values. Preserve serialized payloads. |
| `tests/duplicate-test-double`, `tests/missing-mock-spec`, `tests/fixture-shadowing` | Share repeated test doubles, give mocks a spec and rename fixtures that shadow shared setup. |
| `tests/inline-cleanup` | Reported once at least three tests of a module repeat the same cleanup. Move that lifecycle into a fixture. Keep cleanup that belongs to one scenario, such as releasing a gate, in the test. |
| `tests/independent-case-loop`, `tests/bundled-exception-cases` | Parameterize independent cases of one operation and write separate tests for different operations. Keep ordered state transitions together when later assertions depend on earlier actions. |
| `tests/parameter-dependent-branch` | Pass expected outcomes as parameters when cases share a scenario. |
| `complexity/excess-constructor-parameters`, `complexity/duplicate-parameter-group` | Review long signatures for related options while preserving public keyword arguments. Keep the shared public options of `run`, `submit` and `stream` consistent. |
| `api/foreign-reexport` | Check ownership before adding a cross-package re-export. Existing SDK import paths are compatibility commitments. |

Prefer tests through public behavior. Exercise the model adapter through
requests, the sandbox worker through its JSON boundary and skill reads through
the file interface. Keep independent reference calculations in test support.
Give async waits local deadlines so a missing signal fails at its source.
