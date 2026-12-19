# Architecture as code

## A DDD layout


```yaml
version: 4
project:
  root_packages: [backend, agent]
  source_roots: [backend/src, libs/agent/src]
  test_roots: [backend/tests, libs/agent/tests]

architecture:
  features: {root: backend.features}     # every child package is a feature
  shared: [backend.shared, backend.env]  # importable everywhere, imports no feature
  composition_root: [backend.main, backend.app]
  wiring: [backend.features.*.infrastructure.di]
  layers:
    domain: {feature_path: domain, may_depend_on: []}
    application: {feature_path: application, may_depend_on: [domain]}
    infrastructure:
      feature_path: infrastructure
      modules: [backend.platform, agent]  # packages outside the features
      may_depend_on: [domain, application]
    presentation: {feature_path: presentation, may_depend_on: [application, domain]}
  cross_feature:
    default: deny
    allow:
      session.presentation: [auth.presentation]
      orders.application: [catalog.domain, billing.domain]

tests:
  layout: mirror
  mirror: "{root}/{path}/test_{module}.py"
```

- **Layers** hold inside every feature: `domain` must not import `infrastructure`.
- **Features** may only import each other through `cross_feature.allow`. The string form
  in a list allows a layer pair for all features. A map names the importer on the
  left and all its allowed targets on the right. The reverse direction needs its own entry.
- **Central packages** such as a platform or a workspace library belong in their
  layer's `modules` list. The layer rules then apply between them and the features (a feature's domain
  must not import `backend.platform`), and they must not import features.
- **Features inside a layer**: a layer's `modules` may hold the features root, such as
  plugins in `app.plugins` under the `plugins` layer. Each feature keeps that layer and
  must not import another without `cross_feature.allow`. The root's initializer stays
  central and may re-export its features. Set `features.include_modules: true` to make
  direct child modules such as `app/plugins/skills.py` features too; by default only
  child packages are. A binding inside a feature package still takes precedence.
- **Wiring** modules (whole-segment `*` allowed) keep their feature and layer and may cross
  layer boundaries. Feature wiring may also cross feature boundaries. Composition roots,
  other wiring modules and their package facades may import declared wiring. Central or
  shared wiring keeps the prohibition on importing features.
- Every module should belong somewhere: an unclassified module is exempt from all
  layer and feature boundary checks, so architecture/unclassified-module warns about it. Composition-root/wiring
  import restrictions and configured cycle checks still apply.

`smelt init` infers most of this: features, layers, shared and settings modules, the
composition root including an app factory (imported or named as a `"backend.app:app"`
server target), wiring patterns, central packages by name and
the mirror pattern the existing tests follow. Review it before adopting its findings.
It follows the names a composition root imports through package facades into their
definitions (`FEATURES = (chat.feature, ...)`); a module whose definition is built from
providers, such as a `feature.py` assembling `TelegramProvider`, becomes wiring, and the
config comment shows the chain. Merely importing framework types changes nothing. An
unclassified package only the root uses is proposed as a commented-out candidate with its
chain and confidence, never applied silently.
In a uv workspace it lists every declared member with the packages it found or why it
skipped it (`tool.uv.workspace.exclude`, no Python package); namespace packages without
`__init__.py` count under `src/` and where `tool.uv.build-backend` declares them.
Its starter policy explicitly allows third-party packages and checks direct imports.
Review these decisions: to keep frameworks out of the core, set e.g.
`domain.third_party: {default: deny, allow: [pydantic]}` under `architecture.layers`.
Set `architecture.import_graph.transitive: true` to check indirect dependencies through
all reachable project modules, including helpers, facades and allowed layers:

```yaml
architecture:
  import_graph:
    transitive: true
  layers:
    domain:
      root_path: domain
      third_party: {default: allow, deny: [sqlalchemy, fastapi]}
```

A chain such as `app.domain.model → app.shared.utils → sqlalchemy` now violates
the domain's third-party policy even though its own imports look clean. Layer,
cross-feature, shared and composition-root rules also check reachable targets.
Findings point at the originating import and include a deterministic shortest
chain; JSON includes the source line of every hop. Cycles terminate safely, and
`architecture.import_graph.type_checking: ignore` removes guarded imports at every hop.
Direct violations are not repeated as indirect ones for the same target.

One forbidden import in a low-level module makes every module that reaches it a
finding. The text and concise reports list direct findings first and show the
indirect findings of a rule under the direct finding of that rule whose import lies
on their chain, as `+1420 indirect findings through this import`; `--verbose` lists
them. An indirect finding without such a cause, such as a path of allowed imports
into a forbidden layer, stays listed on its own. The summary counts the direct
errors, and JSON keeps every finding and adds a `cause` group per direct finding.

This is a module-graph check: importing one name from a facade also makes the
facade's other imports reachable. A layer's `may_depend_on` and cross-feature
allowances must permit all reachable targets when transitive checking is enabled.
The package's public-entry-point contract ([api/forbidden-module-import](rules/api/forbidden-module-import.md)) still
allows intentional symbol re-exports. External packages are leaves; smelt does
not inspect their implementation. No `import-linter`
dependency or separate contracts are needed for these indirect checks.
Transitive checking remains off by default, including in starter policies.

Production edges include calls to an unshadowed builtin `__import__` and
`importlib.import_module` (including imported aliases) with a single absolute
string literal, positional or passed as `name=`. Existing policies can now
report these edges. A direct finding identifies the loader in `expected.loader`
and an indirect witness lists `expected.dynamic_imports`. A unique binding must
precede the call in the same or an enclosing suite. Star imports, rebinding
anywhere in the file and indirect loader references can prevent recognition.
With graph rules active, `check --show-coverage --format json` lists recognized
calls with computed targets, relative names, ambiguous arguments or missing
local modules under `coverage.unresolved_imports` when present. Such calls add
no edge. Smelt never executes the loader.

### Restrict direct importers

Keep a dependency behind an adapter even when the entire layer may use it.

```yaml
architecture:
  importers:
    yaml:
      only: [app.skills.files, app.adapters.**]
```

This activates [architecture/forbidden-importer](rules/architecture/forbidden-importer.md). In a uv workspace declare it at
the root. The dependency includes dotted descendants (`yaml.events`, but
not `yaml_tools`). An importer is exact unless it ends in `.**`, which
includes the named module and its descendants. An empty list denies all
direct production imports. Function-local imports and aliases count.
Type-only imports follow the graph setting. Indirect consumers can call
the adapter even with transitive checking on. All other boundaries still
apply to the adapter.

Omit `reason` when it would just repeat `only`. Add it to explain an exception,
name the API callers should use, or describe a constraint. For example,
`reason: Use app.skills.files.read_document to preserve source locations.`
Smelt shows the reason in `smelt context` for allowed importers and in the
hint for a forbidden import.

When one integration owns several import roots, name the policy and list them
under `dependencies` instead of repeating the policy per root. Findings name the
matched dependency and the policy:

```yaml
architecture:
  importers:
    mcp-client:
      dependencies: [fastmcp, mcp, jsonschema, httpx]
      only: [app.plugins.mcp.**]
```

A dependency belongs to one policy at most; the single-dependency form above
stays valid.

With `import_graph.transitive: true`, every layer that reaches an owner still
needs the dependency in its `third_party` policy, because "this layer must not
even load it" can matter for startup cost or optional extras. When ownership is
the only concern, set `indirect: allow` on the importer policy:

```yaml
architecture:
  importers:
    yaml:
      only: [app.skills.files]
      indirect: allow  # default deny
```

A layer that reaches `yaml` only through an allowed importer then needs no
grant. Direct imports stay checked by the importer's own layer and by
architecture/forbidden-importer, and a path that avoids every allowed importer is
still reported, with that path as its chain. architecture/eager-optional-import
is unaffected. `smelt context` shows modules outside the owner that they may
reach the dependency only through it.

A misspelled dependency would switch the policy off. After a complete check,
a name that matches no analyzed import, first-party module, installed module
or declared dependency is a configuration warning, with a close match when
there is one. A name the project metadata or the environment knows stays
silent, so a policy can keep out a dependency nobody imports yet.
`--changed`, `--staged` and path-limited checks do not judge names.

### Keep optional extras out of startup

```yaml
architecture:
  optional_imports:
    extras:
      audio:
        entries: [app, app.cli]
        imports: [sounddevice]
```

Declare this policy at the project or workspace root to enable
[architecture/eager-optional-import](rules/architecture/eager-optional-import.md). Map each extra explicitly to its Python imports.
Distribution names do not reliably identify import roots. The check follows
unconditional imports and re-exports from the listed modules, independently
of the graph's transitive and type-only settings. It reports the first import
on a shortest path to each optional dependency. Import names that match
nothing are reported as for [importers](#restrict-direct-importers).

When several extras protect the same public entry points, declare them once.
Use `add_entries` to extend the defaults or `entries` to replace them for
one extra. `smelt context` lists the effective entries per extra.

```yaml
architecture:
  optional_imports:
    default_entries: [app, app.plugins, app.testing]
    extras:
      models: {add_entries: [app.models.adapter], imports: [pydantic_ai]}
      mcp: {imports: [fastmcp, mcp, jsonschema]}
      tests: {entries: [app.testing], imports: [pytest]}
```

An extra needs at least one effective entry. Here `models` checks four,
`mcp` checks three and `tests` checks only `app.testing`.

Direct literal loader calls in expressions and assignments count. Conditions,
fallbacks, deferred bodies and unresolved loaders are outside this analysis.
Smelt does not simulate calls, implicit parent initialization or import order.
Keep smoke tests for package imports and CLI help in an installation without
the extra. Check the protected entries with `smelt context`.

### Restrict names on a public entry point

A public facade can serve multiple callers. Limit the names available to
one of them with [api/forbidden-symbol-import](rules/api/forbidden-symbol-import.md).

```yaml
architecture:
  packages:
    auth:
      match: app.auth
      public: [api]
      symbols:
        api:
          app.orders.presentation.**: [current_user]
```

The key must occur literally in `public` (use `.` for the package).
Selectors use the direct importer syntax. Every matching list applies.
Unlisted consumers retain their existing access. The rule checks directly
resolved names before local aliasing, so `from app.auth.api import
CookieSettings as Settings` still requests `CookieSettings`. It follows
static re-exports and includes verified canonical ownership where available.
A module alias, submodule, star import, dynamic attribute or ambiguous
re-export provides no evidence of a particular symbol use. This check covers
production imports and respects the type-only setting. It never grants access
through another boundary. Inspect matching policies with `smelt context`.

### Review cross-feature permissions

Run `smelt check --show-coverage --format json` with architecture/cross-feature-import or meta/unused-allowance active.
Under `coverage.allowance_usage` each default-deny entry has a source file,
key and distinct importer/target pairs. Locations, resolved symbol names
and a shortest indirect path explain the matches. `also_allowed_by` lists
zero-based indexes in the same allow list. Two names on one edge count once.

- `used` means at least one match needs this entry.
- `overlapping` means every match has another permission. Review the selectors
  together. Removing all overlapping permissions can break valid imports.
- `unused` means no observed match. Enable `meta/unused-allowance: hint`
  for [meta/unused-allowance](rules/meta/unused-allowance.md). Document planned access and review future
  uses before removing a permission. Smelt never removes it.
- `unassessed` covers partial, staged or changed checks, coverage gaps,
  excluded sources, omitted workspace members and unresolved imports in
  the governing architecture. Type-only edges follow the graph setting.

### Cross-feature allowances

The starter leaves `cross_feature.allow` empty; declare intended
feature relationships explicitly. A global `application -> application` pair permits
that dependency between **every** feature.

`smelt context` describes the policy that applies to its target, including wiring and
composition-root exceptions, third-party defaults and direct/transitive coverage. It
accepts feature names, dotted module names and source paths, including planned `.py`
files under existing source packages. For a new feature, context projects the feature
and layer from the declared architecture and sets `feature_planned` in JSON. If a
syntax error prevents analysis, the briefing
is still available and its violation counts are marked unavailable (`violations: null`
and `analysis_error` in JSON). Central and wiring modules have explicit JSON flags.


## Layer placement and permissions

In version 4, `layer_root` supplies the package for a layer with no explicit
placement. In this example, `kernel` covers `sdk.kernel`. The two packages
under `contracts.modules` replace the inferred `sdk.contracts` binding.

```yaml
architecture:
  layer_root: sdk
  default_third_party: deny
  layers:
    kernel:
      may_depend_on: []
    contracts:
      modules: [sdk.errors, sdk.models]
      may_depend_on: [kernel]
      third_party: {allow: [pydantic]}
    application:
      may_depend_on: [contracts]
      third_party:
        default: allow
        deny: [fastapi, sqlalchemy]
```

Read each list from the importing layer to its permitted targets. Here
`application` may import `contracts`. It may not import `kernel` directly.
Layer order grants no access. Turning on `import_graph.transitive` also
checks reachable targets against each layer's list.

- `modules` names fully qualified prefixes. The longest matching prefix wins.
- `root_path` places a layer inside **each** root package. Use `feature_path`
  inside each feature when `features` is configured. Either relative path
  can have additional explicit `modules`. Each placement disables automatic
  assignment for that layer.
- `default_third_party` applies to the layers in this policy and defaults to
  `allow`. A layer can set its own `third_party.default`. With a deny default,
  the `allow` list grants exceptions. With an allow default, the `deny` list
  blocks packages. The example permits Pydantic in `contracts` and blocks
  FastAPI and SQLAlchemy in `application`. Standard library imports are unaffected.

## Libraries and mixed package layouts

When a layer spans several packages, declare their fully qualified module names
in `architecture.layers.<layer>.modules`. A package prefix covers all descendants.
Use a more specific prefix for a subtree or file that belongs to a different layer.

```yaml
architecture:
  layers:
    values:
      modules: [sdk.diagnostics, sdk.errors, sdk.error.types]
    adapters:
      modules: [sdk.error, sdk.openapi]
      may_depend_on: [values]
```

Here `sdk.error.registry` inherits `adapters` from `sdk.error`, and
`sdk.error.types` belongs to `values`. `path` is optional for layers assigned this
way. You can set both keys when a layer also has a repeated path inside features.
Explicit module bindings cover central code outside the feature grid and take
precedence over relative `path` matching. The most specific prefix wins, and
conflicting layers for the same prefix are rejected. A child assignment that
repeats its nearest parent's layer produces an advisory configuration warning.

Before adding a file, run `smelt context sdk/error/registry.py --format json`.
`layer_assignment` identifies the matching prefix, declaring file, config key
and whether the assignment was inherited. An inherited match needs no extra YAML.
When the new code belongs to another layer, add the narrowest intended prefix to
that layer's `modules` list. Run `smelt check --strict-coverage --fail-on warning`
to verify placement and import boundaries.

## Strict policy coverage


Enable `architecture/uncovered-source` in the root `rules`, or use
`smelt check --strict-coverage`, to fail when production source escapes package
selection or has no architecture role.
Folder names, layer names and frameworks come from your policy. Flat libraries,
feature-only architectures and custom layers work without adopting a DDD layout.
Outside uv workspaces, declare the relevant import roots in `source_roots`.
Unreadable or invalid workspace metadata is an analysis error in strict mode;
configured mode records discovery uncertainty and marks coverage incomplete.
The inventory discovers Python files independently of `root_packages`, under the
configured source roots and declared uv workspace members. Packaging exclusions
in `tool.uv.workspace.exclude` do not hide source from this inventory.

```yaml
project:
  root_packages: [backend, client]
  source_roots: [backend/src, libs/client/src]
  exclude:
    - path: "libs/client/src/client/generated/**"
      reason: "Generated SDK; regeneration and drift are checked separately."
rules:
  architecture/uncovered-source: error
```

Each discovered source has one status:

- `governed`: a declared layer, feature-only policy, shared, central, wiring or
  composition-root role applies.
- `facade`: a package initializer containing imports, documentation and package
  metadata, including guarded imports and the standard package-version lookup.
  Implementation functions and classes in an unclassified initializer are gaps.
- `unclassified`: analyzed source has no architecture role.
- `uncovered`: source exists outside the selected packages or is not an importable
  module. The diagnostic names its package and import root where possible.
  Loose scripts need a governed package or a reasoned tooling exclusion;
  `root_packages` selects package directories rather than individual Python files.
- `excluded`: an explicit project exclusion applies. Strict mode requires a
  `{path, reason}` entry with a nonempty reason; string globs remain supported in
  the default `configured` mode.

`coverage.complete` means every discovered production source has a policy, is a
package facade, or has a reasoned exclusion. It describes policy assignment;
`scope.rules` and `coverage.imports` describe the checks actually run. Correct
behavior still needs type checking and tests. Configured test roots, workspace
`tests/` and `test/` directories, hidden directories and environment/cache
directories are outside production discovery. Independent runtimes outside the
declared roots/workspace need their own configuration and check.

The normal JSON report includes counts and scan roots. Add `--show-coverage` for
the per-file inventory, including feature, layer, source root, policy references
and exclusion reason. Text output groups related missing files into one decision
while JSON retains every path. The text summary also reports incomplete policy
assignment in `configured` mode, which preserves the existing exit behavior.

Strict coverage findings (`architecture/uncovered-source`) remain errors even in `--changed`, path-scoped
and `--select` runs. Inline/config ignores and debt cannot hide them; disabling or
demoting architecture/uncovered-source in strict mode is rejected. Recording or pruning debt requires
complete coverage first. Resolve the placement or document a deliberate exclusion.

`smelt context <path> --format json` includes the file's coverage status and policy.
It also explains uncovered source discovered outside `root_packages`. A planned
path reports whether its placement has a role without claiming the file has been
analyzed. Use this before writing code, then run the strict check after editing.
