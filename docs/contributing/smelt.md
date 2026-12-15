# Smelt policy and review guidance

Harnessed pins `smelt-cli` 0.25.0 in the development group. The executable
policy in `smelt.yaml` complements Ruff, ty, runtime tests and the architecture
suite. [Smelt 0.25.0 release](https://github.com/mathisarends/smelt/releases/tag/v0.25.0)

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

A layer's third-party allowlist covers transitive use, so it cannot say which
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

The architecture tests enforce what the policy cannot express, such as plugin
independence: Smelt rejects a features root that overlaps explicit layer modules.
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
| Error | Import cycles, foreign private access, unused public surface and source conventions such as explicit enum values, duration units, YAML filenames, named inline calculations, no mutable collection fields in frozen dataclasses, no conditional `**` in dictionary literals, declared keywords in place of `**kwargs`, at most twelve private top-level definitions per module, reasons on every tool suppression and no comments or docstrings that only restate a name, and `Error` suffixes in place of `Exception` and `errors` for exception modules. |
| Error | Test quality checks cover private access, patch targets, observable outcomes, bounded waits, awaited mocks, deterministic data and tracked skip reasons. At most three patches per test. Architecture and executable example tests run without mocks. |
| Error (package policy) | `complexity/excess-comprehension-steps` allows one loop and `complexity/excess-constructor-decisions` allows two decisions in `models.pydantic_ai`, `plugins.mcp` and `integrations.sandbox.worker`. |
| Warning | `api/excess-package-import-paths`, parameters beyond the third positional one, unused inline suppressions, logger placement, package re-export spelling and re-exports that bypass an immediate subpackage's initializer. |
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

The catalog review leaves these rules inactive for the current project.

| Rules | Project policy |
| --- | --- |
| `architecture/cross-feature-import`, `architecture/composition-root-leak`, `meta/unused-allowance` | The layer map and architecture tests cover plugin independence and internal imports from the SDK. The project has no feature-layer map or standalone composition root. |
| `architecture/member-boundary`, `architecture/undeclared-member-dependency`, `layout/workspace-layout-convention` | Harnessed is a single uv project. |
| `api/forbidden-symbol-import` | Every consumer of a facade may use all of its exports. |
| `architecture/unclassified-module` | Strict coverage already requires an architectural assignment for production source. |
| `complexity/excess-module-imports` | Layer boundaries and the tool package's fan-out threshold cover import coupling where the expected dependency is known. |
| `layout/module-docstring-convention` | Docstrings describe useful module contracts. `style.private_modules` stays unset because private module names distinguish implementation modules such as the sandbox worker client. |
| `layout/callee-before-caller` | Methods are grouped by lifecycle and protocol. Definition order covers the outer structure. |
| `idioms/prefer-callable-instance` | Approvers, summarizers and responders have named protocol methods. |
| `modeling/missing-dataclass-option`, `modeling/prefer-project-base-class`, `modeling/prefer-domain-exception` | Dataclass options follow ownership and runtime requirements. Plugin configs, provider data, and kernel and SDK exceptions have distinct contracts. |
| `frameworks/prefer-pydantic-model` | Both `TypedDict` declarations type keyword arguments inside the SDK. Neither is an input boundary. |
| Other `frameworks` rules | The project has no Pydantic Settings models, Dishka providers or FastAPI routers. |
| `tests/misplaced-test`, `tests/missing-mirror-test` | Tests are grouped by behavior, with separate consumer typing contracts, rather than mirrored module paths. |

## Reviewed exceptions

Inline exceptions carry a reason at the reported statement.
The import fan-out exception is described under the architecture policy. Another config exception permits private access only in
`tests/core/session/test_image_cache.py`, whose purpose is to measure byte and
entry limits, eviction and reuse. Public asset behavior remains in separate tests.

The inline exceptions cover the decorator exported by the SDK, subscription
buffer ownership, deterministic lock contention, cgroup enforcement and private
worker transport tests. `call` and `assert_tool_called` in `harnessed.testing`
accept open keywords because the scripted tool names them. These exceptions
preserve important invariants without publishing implementation details as
supported APIs. The remote-image regression exercises
attachments through `Agent.run` and checks the model request instead of calling the private image conversion method. New
exceptions need equally specific evidence.

Name one full `family/finding` rule on the reported statement or its multiline
header. Include the reason after `--`; without it the finding stays visible.

```python
async with log._lock:  # smelt: ignore[tests/private-access] -- Force admission contention.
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

## Review advisory findings

Check each finding against the behavior its owner must preserve. Keep the
public API stable when a suggested change would affect callers.

| Rules | What to review |
| --- | --- |
| `tests/duplicate-test-double`, `tests/missing-mock-spec`, `tests/fixture-shadowing` | Look for repeated test doubles, mocks without a spec and fixtures that shadow shared setup. |
| `tests/parameter-dependent-branch` | Pass expected outcomes as parameters when cases share a scenario. |
| `tests/inline-cleanup` | Reported once at least three tests of a module repeat the same cleanup. Move that lifecycle into a fixture. Keep cleanup that belongs to one scenario, such as releasing a gate, in the test. |
| `modeling/anonymous-dict-return`, `typing/literal-duplicates-enum` | Consider a named record for fixed dictionary keys and reuse an existing enum when a literal union repeats its values. Preserve serialized payloads. |
| `complexity/excess-constructor-parameters` | Review long constructor signatures for related options while preserving public keyword arguments. |
| `api/foreign-reexport` | Check ownership before adding a cross-package re-export. Existing SDK import paths are compatibility commitments. |
| `complexity/excess-attribute-depth`, `complexity/duplicate-parameter-group` | Check ownership before shortening access paths. Session control, parent logs and child inboxes have distinct lifetimes. Keep the shared public options of `run`, `submit` and `stream` consistent. |
| `complexity/excess-comprehension-steps`, `complexity/excess-constructor-decisions` | Extract cohesive work while preserving generator laziness, constructor validation and optional imports. |
| `modeling/dataclass-field-mutation`, `modeling/mutable-field-in-frozen-dataclass` | Distinguish a stateful owner from an immutable snapshot. Copy shared collections into read-only values for snapshots. |
| `idioms/loop-invariant-collection`, `idioms/redundant-getattr` | Preserve guards and empty-loop behavior when moving calculations. Use direct attribute access for guaranteed fields. |
| `tests/independent-case-loop` | Parameterize independent cases. Keep ordered state transitions together when later assertions depend on earlier actions. |

Prefer tests through public behavior. Exercise the model adapter through
requests, the sandbox worker through its JSON boundary and skill reads through
the file interface. Keep independent reference calculations in test support.
Give async waits local deadlines so a missing signal fails at its source.
