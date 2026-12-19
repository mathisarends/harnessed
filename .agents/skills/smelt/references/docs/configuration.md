# Configuration and inheritance

Use `smelt.yml` for project configuration. `smelt init` creates it by default.
`smelt.yaml` is also supported. With both names in one directory, automatic
discovery picks `smelt.yml`.

| Key | Root | `extends` base | uv member | How policy resolves |
| --- | --- | --- | --- | --- |
| `version` | Required after composition | Optional | Optional | The root uses version 3 or 4. A member can set its own version. |
| `extends` | Local files, installed package files | Local files, installed package files | Unavailable | Bases apply first, in the listed order. A local path is relative to the file declaring it. |
| `project` | Roots, package selection, workspace, exclusions | Optional defaults | `exclude` only | Root source/test roots apply inside each member. Member exclusions add to the root exclusions. |
| `rules` | Shared rule settings | Optional layer | Member settings | Base, root, member, then closest applicable `overrides` entry. A member needs a reason to lower inherited severity. |
| `style` | Shared source conventions | Optional defaults | Member conventions | A member inherits root values option by option. Changing an inherited value requires a reason. |
| `overrides` | Root-owned packages | Optional entries | Member-owned packages | The closest matching package that sets an option wins. |
| `style.forbidden_names`, `style.file_naming` | Workspace-wide | Optional defaults | Inherited | Apply from the root throughout the workspace. |
| `architecture.features`, `layers`, `shared`, `composition_root`, `wiring`, `cross_feature` | Root-owned packages | Optional defaults for the root | Member-owned packages | Each project declares its own local layout. |
| `architecture.packages` | Package APIs of root-owned packages | Optional entries for the root | Package APIs of member-owned packages | Each applicable package API constrains its callers. |
| `architecture.members`, `architecture.import_graph`, `architecture.canonical_exports` | Workspace-wide | Optional defaults | Unavailable | The root governs member boundaries, graph options and canonical exports. |
| `tests` | Workspace-wide | Optional defaults | Inherited | Apply from the root throughout the workspace. |
| [`docs.budgets`](#document-word-budgets) | Workspace-wide | Optional defaults | Inherited | File globs are relative to the project root. |
| `ignore`, `debt` | Shared ignores and fallback debt | Optional defaults | Member-relative paths | Member ignores add to root ignores. A member debt file takes precedence for that member. |

In the `extends` chain, mappings usually merge and lists replace. Each `rules`
map is a layer. A reasoned style option replaces the entire inherited option,
including any previous reason. Workspace members inherit root policy directly.
The root and each member own their internal architecture.

Configure each fixed check by its individual full name. Rule names have
the form `family/finding`. The value activates that check and sets its severity.
A family selector can disable or cap rules that are already active.
See [families](rule-selection.md#families).
The same names appear in YAML, CLI selection, `explain`, diagnostics and JSON.
Use the [complete v3 example](https://github.com/mathisarends/smelt/blob/main/docs/proposals/billing-v3.yml) to see a project with
layer rules, package APIs, test policies, local overrides and a reasoned exception.
The [upgrade guide](upgrading.md#use-full-rule-names) explains the cutover.

## Document word budgets

Set a maximum word count for each document you want to keep short. This
example gives the root README a larger budget than individual skills.

```yaml
docs:
  budgets:
    AGENTS.md: 300
    CLAUDE.md: 100
    "**/SKILL.md": 500
    CONTRIBUTING.md: 800
    README.md: 1500
```

A nonempty map enables [docs/excess-document-words](rules/docs/excess-document-words.md).
Use project-relative file paths. `README.md` matches only the root file,
`docs/*.md` matches direct children, and `**/SKILL.md` includes the root
and all subdirectories. Quote globs that start with `*`. If several patterns
match, the smallest limit wins. Limits are nonnegative integers. Zero permits
only an empty file or whitespace. Unmatched files and project exclusions are
skipped. A missing file produces no finding.

Each file contributes only its own whitespace-separated words, including
headings, code and front matter. For example, a `CLAUDE.md` containing only
`@AGENTS.md` counts as one word. To limit the total including imported
instructions, configure the separate [instruction budget](https://github.com/mathisarends/smelt/blob/main/docs/agent-workflow.md#budget-the-instruction-files).
Both checks can run together.

## Version 4

New projects start with version 4. For earlier formats, see the
[upgrade guide](upgrading.md#upgrade-to-yaml-version-4). The
[architecture guide](architecture.md#layer-placement-and-permissions) explains
how to assign modules and set permissions. The examples below use v4 unless
they specify an earlier version.

The following policy applies one package requirement to two packages and
sets a shared convention with a more specific exception.

```yaml
version: 4
project:
  root_packages: [app]
  exclude:
    "build/**": Generated wheels.
architecture:
  packages:
    - match: [app.orders, app.billing]
      required: [models, service]
overrides:
  - match: [app.orders, app.billing]
    style: {reexports: all, future_annotations: when-needed}
  - match: app.orders
    style: {reexports: alias}
```

Both packages keep `future_annotations: when-needed`. Only `app.orders` uses
`reexports: alias`. Smelt resolves each option and rule independently. The
closest package wins, then the pattern with more literal segments, then the
later entry. All applicable API boundaries still constrain callers. With
`extends`, use named maps when a child should amend individual entries. An
override or package list replaces the corresponding list from a base.

## A small Python project

For a project containing `src/harnessed/` and `tests/`:

```yaml
# yaml-language-server: $schema=.smelt.schema.json
version: 4

project:
  root_packages: [harnessed]
  source_roots: [src]
  test_roots: [tests]

rules:
  layout/definition-order: error
  idioms/bundled-instance-assignment: error
  visibility/prefer-private-symbol: warning
  tests/missing-outcome-check: warning
  tests/vacuous-assertion: warning
  tests/unbounded-wait: warning
  tests/missing-await-assertion: warning
```

Generate this starting selection with `smelt init --maintainability --schema-file`.
The flag chooses what `init` writes; later checks read the configured entries.
The visibility review includes APIs used only by tests. See
[visibility reviews](rule-selection.md#information-hiding).
Plain `init` retains its conservative architecture starter. Neither command
overwrites an existing config without `--force`.

For a flat package, use `source_roots: ['.']`. Root packages can be omitted and
discovered from the source roots. Namespace packages and uv workspace roots are
supported; loose standalone scripts are outside package selection. Source rules
also work without tests. Test roots name the tests that provide review evidence.

Larger projects use the same rule map and add their `architecture` policies.
These conventions do not assign architecture roles: `--strict-coverage` separately
requires every discovered production source to have an architecture policy or a
reasoned exclusion.

## Shared local policy

Independent projects can share explicit policy through `extends`. Each
project still has its own configuration and `--config` invocation.
For one policy across a uv workspace, see [uv workspaces](#uv-workspaces)
instead:

```yaml
# smelt.base.yml (a policy fragment; no project selection is required here)
version: 3
rules:
  architecture/import-cycle: error
  tests/unbounded-wait: warning
```

```yaml
# runtime/smelt.yml
extends: ../smelt.base.yml
project:
  source_roots: [src]
  test_roots: [tests]
architecture:
  features: {root: runtime_extension.features}
rules:
  architecture/uncovered-source: error
  tests/unbounded-wait: error
```

Run `smelt check --config runtime/smelt.yml` from the repository root, or
`smelt check` from `runtime/`; both select the same project and paths.

- `extends` names one base or a list of bases. A base is a relative local file
  path, resolved from the file containing it, or
  [`pkg:<package>/<file>`](#policy-from-an-installed-package). Listed bases
  apply in order, so a later base overrides an earlier one and the file itself
  overrides both. A base may extend other bases, up to 32 files deep. Missing
  files, inheritance cycles, a base listed twice, invalid YAML and duplicate
  YAML keys are configuration errors. There is no remote loading or automatic
  cascading discovery.
- Mappings merge recursively. Explicit child values win. Lists replace the entire
  inherited list, including `[]`; allowances, exclusions and ignores never append
  silently. An empty mapping leaves inherited keys in place. Scalars and `null`
  replace inherited values; the result must satisfy the field's type.
- Defaults, package discovery and cross-field validation run on the complete
  effective configuration. A fragment need not declare `project` or `version`,
  but the combined result must declare `version` (3 or 4) and `project`. The editor
  schema permits fragments; Smelt checks required fields after composition.
- **All project paths use the selected project's directory**, including inherited
  source/test roots, project exclusions, test globs, `ignore.paths` and `debt`.
  For example, inherited `source_roots: [src]` means `runtime/src` above, even if
  written in the repository-level base. Only the `extends` reference itself uses
  its declaring file as the anchor. Dotted module patterns are unchanged.
- `rules` do not merge key by key: every file is its own rules layer, and a
  named setting can replace an earlier setting. Families and `ALL` can
  cap or disable active rules.
  Unknown rules, invalid severities and strict-coverage restrictions still fail.
- An inline style setting with `{value, reason}` replaces the whole option.
  Update the reason when replacing the option in a later file.

With `extends: [pkg:house_policy/base.yml, ../smelt.base.yml]` the package base
applies first, then `../smelt.base.yml`, then the file itself:

| Setting | `house_policy/base.yml` | `../smelt.base.yml` | `smelt.yml` | Result |
| --- | --- | --- | --- | --- |
| `style.forbidden_names` | `[utils, helpers]` | | `[misc]` | `[misc]`: a list replaces |
| `style.imports` | `{style: relative}` | `{max_relative_level: 2}` | | both keys: mappings merge |
| `tests/misplaced-test` | `error` | | `warning` | `warning` |
| `visibility/prefer-private-symbol` | `warning` | `error` | `visibility: hint` | `hint`: a family caps |

`smelt config show --sources` names the file behind each effective value.

### Policy from an installed package

One policy can serve many repositories as a small Python package that holds
only YAML:

```text
house-policy/
  pyproject.toml
  house_policy/
    base.yml
```

```yaml
# smelt.yml in each project
version: 3
extends: [pkg:house_policy/base.yml]
project:
  root_packages: [shop]
```

`pkg:<package>/<file>` names a file inside a top-level package directory on
the import search path of the Python environment that runs Smelt. Install the
policy beside `smelt-cli`, pinned like it: a Git tag is enough, for example
`house-policy @ git+https://github.com/acme/house-policy@v3` in the dependency
group or the hook's `additional_dependencies`. Smelt reads the file without
importing the package, so the package needs no code and none of it runs.

- The package name is one import name (`house_policy`); the file is a relative
  path below it without `..`.
- A package base can extend files beside it with a relative path, and other
  packages with `pkg:`.
- `smelt config migrate --write` rewrites the project's own files only. Migrate
  the policy package in its repository, through a project that extends the base
  by its relative path.
- A missing package is a configuration error that names the reference.

### Reviewing the v3 rule catalog

Run `smelt config migrate --review-v3` on a valid v2 project to inspect the
new names and merged severities. The command resolves inherited settings
and compares the applicable checks at the root, in workspace members and in
matching packages. For instance, if one package enables only the test-only
function review, the output shows which other visibility checks are off.
A layer without a third-party restriction keeps that distinction.

The review lists affected YAML and inline exceptions. It also flags changed
family membership, missing reasons, plugin namespace collisions
and debt files with recorded findings. Resolve [retired expression filters](upgrading.md#inline-call-arguments)
before reviewing the remaining rules. The review reads the Python
files in the project inventory. It cannot determine whether a justification
still covers a broader rule or convert individual debt entries. An exception
that already uses the new name of a merged rule counts as reviewed.

The command returns 1 for decisions to review, 2 for invalid input and 0
otherwise. It never writes files and cannot be combined with `--write`.
Version 1 and 2 files require conversion. Preview the conversion to v3 with
`smelt config migrate`. Once the review is clear, `smelt config migrate --write`
updates the local base, project and member files, the release in their editor
schema URL and empty debt files. The command leaves source comments and recorded
debt untouched.

### Rule parameters

Put each limit with the rule it controls. A first parameter-only entry at the
root activates the catalog severity. An inherited severity, including `off`,
survives a change to the threshold alone. Test parameters apply project-wide.

```yaml
rules:
  complexity/excess-positional-parameters: {max: 0}
  modeling/anonymous-dict-return: {severity: hint, min_keys: 4}
  tests/missing-skip-reason: {severity: warning, reason_pattern: 'PROJ-\d+'}
  tests/duplicate-test-double: {min_modules: 3}
  tests/inline-cleanup: {repeated_cleanup: {min_tests: 3}}

overrides:
  api:
    match: billing.adapters.http
    style:
      imports: {style: relative, max_relative_level: 2}
    rules:
      modeling/anonymous-dict-return: {min_keys: 5}
```

The API package keeps the inherited hint and changes its threshold to five
keys. Other packages still use four. For the default import depth write
`style: {imports: absolute}` or `style: {imports: relative}`.

### Inspecting the resolved policy

`smelt config show` prints the resolved root policy. Add `--sources` to see
`config`, `sources` (bases first, then the root and member files), `origins`
(explicit YAML key locations and their declaring files) and `rule_selectors`
(matches for broad selectors). A workspace adds `workspace_members` containing
the settings from each member file. Use `--format json` for structured output.
Defaults and discovered package names have no declared origin. Use
`smelt context PATH` to see which values, rules and reasons govern a particular
module, including a planned path.

Every check reloads policy inputs before analysis reuse. Staged checks read every
local base from the captured Git index, never from unstaged working files; local
bases must therefore be staged and inside the repository. A package base is
read from the installed package. Editing a base invalidates dependent
staged results, including when the project YAML itself is unchanged. `--changed`
and `--staged` continue comparing old and new source under the same effective
current/index policy. Run a full check to inventory findings after changing policy.
An explicit check path naming any loaded base widens that project's check to
the whole project. It does not automatically run other project configurations.
The maintainer evaluation runner records every policy input's SHA256 in
`config_inputs` and rejects a comparison if a base changes during evaluation.

## uv workspaces

A uv workspace is checked as one project: one analysis, one import graph and one
report. Cross-member usage therefore counts, so a function in `packages/core`
that only `services/api` calls is not reported as unused. The root config
declares the workspace and the shared policy:

```yaml
# smelt.yml (workspace root, next to the pyproject.toml with tool.uv.workspace)
version: 4
project:
  workspace: uv
  test_roots: [tests]
style:
  future_annotations: when-needed
rules:
  complexity/excess-positional-parameters: {severity: warning, max: 3}
  tests/missing-outcome-check: warning
architecture:
  members:
    "services/*": {may_depend_on: ["packages/*"]}
    "packages/*": {may_depend_on: []}
```

- `tool.uv.workspace.members` and `exclude` in `pyproject.toml` select the
  members. Smelt does not keep a second list.
- Root `source_roots` and `test_roots` apply inside every member. A member
  contributes those that exist, for example `services/api/src` and
  `services/api/tests`. Without `source_roots`, each member uses `src/` if it
  holds a package and otherwise the member directory itself. Test roots at the
  workspace root, such as end-to-end tests in `tests/`, are included too. Root
  source roots count only when the root `pyproject.toml` has a `[project]`
  table, because uv then treats the root as a member.
- Top-level package names must be unique across members. `root_packages`
  defaults to every member's packages; an explicit list narrows them.

Set a common package layout in the workspace root and enforce it with
[layout/workspace-layout-convention](rules/layout/workspace-layout-convention.md).

```yaml
project:
  workspace: uv
  workspace_layout: src
rules:
  architecture/undeclared-member-dependency: error
  layout/workspace-layout-convention: error
```

With `src`, a member at `services/backend` places its top-level package at
`services/backend/src/backend/`. With `flat`, the same package belongs at
`services/backend/backend/`. The check compares each selected top-level package
with the member's directory name. For the root project it uses `project.name`
from `pyproject.toml`. A name such as `core-lib` becomes `core_lib` in the import
path. For a workspace with both layouts, omit `source_roots` during migration so
Smelt discovers packages in both types of members.

Keep each member's architecture and exceptions in its own `smelt.yml`. A member
without this file still inherits the shared root settings.

```yaml
# services/api/smelt.yml
rules:
  typing/redundant-future-annotations: {severity: hint, reason: Review legacy forward references first.}
  visibility/prefer-private-symbol: error
  complexity/excess-positional-parameters: {max: 2}
architecture:
  packages:
    http: {match: api.http, public: ['.']}
ignore:
  - {rule: tests/excess-patches, paths: [tests/legacy/**], reason: Migrating.}
project:
  exclude: [{path: src/api/generated/**, reason: Generated client.}]
```

- **Allowed keys:** `version`, `project.exclude`, `style`, `overrides`, `rules`, `debt`,
  `ignore` and `architecture`. The graph policy, member boundaries and canonical
  exports are configured at the root. A member cannot
  set `extends`, `tests` or other `project` keys. Smelt
  reports each of these as an error that names the member file.
- **Paths are member-relative.** `ignore.paths` and `project.exclude` paths are
  resolved from the member directory.
- **`rules` apply by path** to the member's sources and tests. The root's
  setting comes first, then the member's, then the closest style override.
  See [rule precedence](rule-selection.md#workspace-members).
- **`style` options apply to the member's source packages.** A more specific
  `overrides` entry lives in the same member file.
- **Package API and style matches stay with their owner.** Write
  `architecture.packages` and `overrides` in the config of the project
  that owns the matching packages. Anchor member patterns to an owned top-level
  package, such as `api.*`.

`smelt check` from a member directory, or with `--config services/api/smelt.yml`,
loads the workspace root and checks only that member. Run `smelt check` at the
workspace root to include every member. A `smelt.yml` or `smelt.yaml` in a
subdirectory of a member or in an undeclared directory is ignored with a
configuration warning. In strict coverage mode, a member cannot lower architecture/uncovered-source.

### Member architecture

A member's `architecture` describes its own features, layers and boundaries:

```yaml
# services/api/smelt.yml
architecture:
  features: {root: api.features}
  shared: [api.common]
  layers:
    domain: {feature_path: domain, third_party: deny}
    application: {feature_path: application, may_depend_on: [domain]}
```

- Root layers and features govern packages owned by the root project. A member
  declares its own architecture, including when it shares a layer layout with
  another member. An empty or omitted architecture leaves the member without local
  layers. Strict coverage still checks its sources.
- Every module it names (`features`, `shared`, `composition_root`, `modules`,
  `wiring`) must lie inside the member's own packages. Layers without features
  span the member's packages, not the whole workspace.
- Local layer, feature, shared and wiring rules judge dependencies between
  packages of the same owner. Third-party policies apply to imports by that
  owner's layers. Between owners, use `architecture.members` for dependency
  allowlists. Package APIs and import graph checks can use the workspace graph.
- `architecture.import_graph` (which imports count) and `architecture.members`
  (boundaries between members) are set once in the workspace root.
- `smelt context` for a member feature or path shows the member's layers. In
  strict coverage mode, architecture/uncovered-source and architecture/unclassified-module use the architecture that governs each
  module, and `coverage.member_architectures` lists the packages each member
  architecture governs.

Test options remain in the root. A member can declare its own member-relative
`debt` file; see [workspace debt](adoption.md#workspace-debt).

### Reasoned member exceptions

Keep shared style in the root, internal architecture in each member, and
boundaries between members in root `architecture.members`. A member may enable a
rule or raise its severity with a short value. Lowering an inherited severity,
including setting `off`, requires an object with a nonempty `reason`:

```yaml
# packages/legacy/smelt.yml
rules:
  complexity:
    severity: warning
    reason: Migrating legacy constructors before enforcing the root error level.
```

The guard compares effective selectors with the root policy, including rule
activation and shared root style. It applies to member `rules`
and rules in member style overrides. `on` resolves to each rule's catalog
severity before comparison. A more specific entry must carry its own reason if
it weakens the policy. The reason of an overridden family does not carry over.
Empty or whitespace-only reasons are config errors. Strict coverage
cannot be lowered even with a reason. Root rules and style overrides may also use the
object form, but only member weakening requires it. Reasons survive
`config show --sources`; finding severities remain plain values in reports.

A member that changes an inherited source convention must use a nonempty inline
reason beside `value`. This applies to scalar, list and mapping-valued
options. A rule's `max` in member `rules` refines the limit for the member and
needs no reason. Member `style` inherits root conventions, and `overrides` inherits
any matching member value before falling back to the root. A matching value or
an option left open by the surrounding policy needs no reason.
Root style also accepts the inline form. Existing `reasons` maps can still
be read. `smelt context` shows the effective value, source and reason.

```yaml
# packages/legacy/smelt.yml
style:
  future_annotations:
    value: allow
    reason: The legacy API still exports runtime-evaluated annotations.
overrides:
  generated:
    match: legacy.generated
    style:
      dataclass_options:
        value: []
        reason: The generator owns dataclass decorators in this package.
```

`style.forbidden_names`, `style.file_naming` and
`architecture.canonical_exports` are root-only.

### Workspace initialization

Run `smelt init` in a uv workspace root to write a root config and a config in
each discovered Python member. `--maintainability` adds named `rules` entries
to the root. Smelt drafts a local layout when it can infer layers, features,
shared code or a composition root. The commented `architecture.members`
example uses the workspace's member globs and pre-fills the observed target
members. Review the allowed targets before enabling it.
Keep packaging declarations in `pyproject.toml`; architecture/undeclared-member-dependency checks those separately.

Root source roots are omitted so each current or future member uses its own
`src/` directory or flat package layout automatically. Test roots cover `tests`
and `test` inside every member. Non-Python and excluded members are skipped.
Drafts need review before adopting strict coverage or recording debt.

Use `smelt init --member packages/new` to draft just one declared Python member
under an existing `project.workspace: uv` root. The path is workspace-relative.
The root config and other member configs are preserved. Existing `.yml`/`.yaml`
filenames are respected. Without `--force`, any existing target refuses the
entire write before the root config or member configs change.
With `--force`, ordinary workspace init overwrites all generated config targets;
with `--member`, only that member's target is overwritten. With `--schema-file`,
an editor schema is replaced only when identified as Smelt-generated.

### Boundaries between members

Keep internal layers in each member and declare dependencies between members in
the root `smelt.yml`:

```yaml
architecture:
  members:
    "services/*": {may_depend_on: ["packages/*"]}
    "packages/*": {may_depend_on: []}
```

This enables [architecture/member-boundary](rules/architecture/member-boundary.md).
The keys and allowances are workspace-relative path globs, using `*`, `**` and
`?`; `.` names the root project. Every key and every allowance must match at
least one analyzed member (or `.`); a glob that matches nothing, such as a typo,
is a configuration error rather than a boundary that silently checks nothing.
A source member matching no key is unrestricted.
If several keys match, their allowances combine. Imports inside the same member
always pass. Member-local wiring or shared roles do not bypass these boundaries.
Only direct production imports count, regardless of `architecture.import_graph.transitive`;
`TYPE_CHECKING` imports follow the root `architecture.import_graph.type_checking` setting.

`project.workspace: uv` also enables
[architecture/undeclared-member-dependency](rules/architecture/undeclared-member-dependency.md).
A production import of another member
requires a declaration in the importing member's `project.dependencies` or
`project.optional-dependencies`. If the root's member boundary forbids the import,
architecture/undeclared-member-dependency advises removing or moving it. Distribution names come from `[project].name`,
independently of Python package names; for example package `core` can belong to
distribution `core-lib`:

```toml
# services/api/pyproject.toml
[project]
name = "web-api"
dependencies = ["core-lib"]

[tool.uv.sources]
core-lib = {workspace = true}
```

An entry in `tool.uv.sources` alone does not declare a dependency. Sources in the
root apply to all members, and a member's source for a dependency replaces the
root's entry. Workspace sources and local paths must identify the imported
member; an explicit source elsewhere does not supply it. Local source paths are
relative to the file declaring them. Without a source entry, a matching
distribution name counts as declared; Smelt does not validate uv's resolver setup.
Names are normalized, and all marker/extra branches count without evaluating the
analyzer's environment. Development groups and test imports are outside architecture/undeclared-member-dependency.
Members with dynamic dependencies or missing project metadata are skipped rather
than guessed. Invalid static requirements or unreadable metadata are analysis errors.
Only a direct import requires a direct declaration.

Both rules use the existing severity, ignore, suppression and debt mechanisms.
They run on the shared import graph even when members declare different internal
architectures. JSON findings add `member`: the member directory, `.` for workspace
root files, or `null` outside a workspace or without a file location.
`smelt check --statistics --by member` counts findings per member, including hints;
the default grouping remains per rule. `--show-coverage` includes
`coverage.member_boundaries`, the effective root allowlists.

## Options and package exceptions

### Where an exception belongs

Choose the narrowest mechanism that states why the code differs:

| Mechanism | Use it for | Scope |
| --- | --- | --- |
| `project.exclude` | Code that should not be analyzed at all, such as generated clients | Path globs, optional reason |
| `ignore` | Findings of a rule that do not apply to some files or modules | Path globs or modules, any rule, required reason |
| `overrides` | Different conventions, severities or limits for a package | Package `match`; source rules and style options |
| `# smelt: ignore[family/rule] -- reason` | One deliberate exception at one location | One statement; `ignore-next` on the line above it |
| [Debt](adoption.md) | Accepted existing findings you plan to fix | Recorded findings; new ones still fail |

`ignore` and `overrides` are separate on purpose. `ignore` hides
findings and always needs a reason. `overrides` changes the policy that
applies to a package and can also enable a rule there. Use `ignore` for test
files; package overrides cover only production modules.

Findings an `ignore` entry hides are counted, apart from inline exceptions. The
summary reads `11 ignored by policy` next to `4 suppressed`, and JSON reports
carry `summary.ignored`. `--show-coverage` or `--verbose` lists each entry with
the findings it hid and its reason; JSON lists them in `coverage.ignores` with
`--show-coverage`. A finding counts once, on the first entry that matches it.
`--changed`, `--staged` and path-limited checks analyze the whole project and
count the same findings as a full check of the selected rules. After a complete
check, `meta/unused-suppression` reports an entry that hid nothing, such as one
whose paths match no file. Limited checks, and checks whose selection skips the
entry's rules, do not judge entries.

API ownership can be stated separately from export-frequency review:

```yaml
architecture:
  canonical_exports:
    app.error.types.FeatureError: app.FeatureError
  packages:
    errors:
      match: app.error
      min_importers_to_export: 3
```

Both names must resolve to the same analyzed symbol through bounded static
re-export chains. The target must actually be public, including `__all__` when
declared. Missing, conflicting and unverifiable ownership is a config error,
even when api/missing-facade-export is not selected. Without an ownership declaration, existing
api/missing-facade-export behavior is retained. Declaring one owner prevents duplicate facade advice
for that symbol; it does not make other internal aliases public or exempt imports
from layers, package APIs or cycle checks. No callers or exports are
rewritten. Review the existing export paths before adding another API declaration.

Cycle analysis can separately select exact module edges and annotation participation:

```yaml
architecture:
  import_graph:
    cycles: [modules]
    type_checking: include
    type_checking_cycles: ignore
```

This retains annotation imports in dependency-boundary checks while excluding
them from cycle graphs. Defaults remain `cycles: [features, layers, siblings]`
and `type_checking_cycles: include`; `include` respects the global `type_checking`
setting. Existing scopes aggregate architecture nodes and can form cycles without
a connected concrete module cycle. Runtime witness
edges mean outside `TYPE_CHECKING`, including deferred imports, and do not prove
eager import-time failure.

Fixed patterns need no additional policy. Real parameters stay with their concept:

```yaml
overrides:
  ordering-options:
    match: harnessed
    style:
      ordering:
        constants_exempt: true
        fix: off
  supported-integrations:
    match: harnessed.integrations
    rules:
      visibility: off
      layout/misplaced-static-helper: off
  strict-core:
    match: harnessed.core
    rules:
      visibility/prefer-private-symbol: error

tests:
  assertion_helpers: [tests.assertions.assert_response]
  timeout_helpers: [tests.timing.deadline]
  quality_exclude: ['tests/generated/**']
```

`ordering` contains options, not activation. Enable `layout/definition-order` in
`rules`; public must precede private in any customized module/class category list.
Dependencies and execution barriers still take precedence over category order.
`fix: off` disables ordering writes; plain checks are always read-only.

Package `rules` use the same selectors and values as the project map. They apply
to findings originating in production modules of the matching package, including
test-only API findings located in production code. The closest enclosing package
entry wins for each rule. It can change severity, disable a global check, or
enable it only in that package. Conflicting settings for the same concrete package
and duplicate rule entries are config errors. Package rule settings cannot
disable strict coverage. Test-file and project rules are rejected in package
overrides; use reasoned `ignore.paths` for exceptions in test files. Rule metadata
exposes `scope` as `source`, `test` or `project`, and package completions show
only applicable source rules.

Architecture/interface policies and parameterized conventions such as import
style, required modules, mirror layout, forbidden mock paths and patch limits
describe what their rule checks. Declaring one enables its rule at the catalog
severity; a `rules` entry changes the severity or turns the rule `off`. Enabling
a rule whose required policy is missing is a configuration error. See
[rule activation](rule-selection.md#activation-and-precedence).

Source-convention options such as `future_annotations` or
`dataclass_options` can be set directly under `style` for the whole project and
overridden in `overrides`. Enable the matching rule in `rules`, or in the
override's `rules` to check only those packages; see
[project-wide options](structure.md#project-wide-options-and-package-overrides).

A rule that counts something takes its limit as `max` in its own entry, for
example `complexity/excess-positional-parameters: {severity: warning, max: 3}`.
An entry in a style override's or member's `rules` may set only `max`; it keeps
the inherited severity and refines the limit for those files. Families and
`ALL` take no `max`. See [limits](structure.md#limits).

```bash
smelt check --select visibility/prefer-private-symbol,tests/unbounded-wait
smelt check --select layout --ignore layout/misplaced-static-helper
smelt explain tests/missing-await-assertion
smelt rules --format json
smelt config show
smelt context harnessed.core --format json
```

`--select` replaces normal selection. `off` settings and CLI ignores apply; a
closer package entry can deliberately re-enable a globally disabled rule.
`--ignore` excludes the rule across the run. Strict coverage remains mandatory.
`context` reports effective rule severities even for planned source files.
Turning a check off in a package does not report its old debt as fixed.

## Editor completion, hover and validation

By default, `smelt init` adds a modeline pointing to the schema published with
the installed release. Workspace roots and members use the same schema.
Use `--schema-file` for an unpublished checkout to generate the schema locally. Hover content
includes the precise pattern, a bad/good example, repair advice and analysis
limits. Completions show canonical problem names and allowed severities; unknown
names, old switches and invalid values are flagged. After updating Smelt, change
the version in the modeline.

The schema has no effect on checking or activation. For offline editing, write a
local copy beside the config instead; the modeline then names that file:

```bash
smelt init --schema-file             # in a new project
smelt config schema > .smelt.schema.json
```

For an existing YAML, add the modeline manually. A local path in the modeline is
relative to the config file. `init --schema-file` refreshes its own generated
schema and refuses to overwrite an unrelated file at that path.

- **VS Code / Cursor:** install Red Hat's YAML extension. The modeline associates
  the schema with the file. Other YAML Language Server clients can use the same
  comment. See the [language server's schema association documentation](https://github.com/redhat-developer/yaml-language-server#associating-schemas).
- **PyCharm / IntelliJ:** map the schema URL or a local `.smelt.schema.json` using the schema
  switcher or **Languages & Frameworks → Schemas and DTDs → JSON Schema Mappings**.
  See [YAML schemas in PyCharm](https://www.jetbrains.com/help/pycharm/yaml.html#json_schema).

The exported schema documents configuration shape. File existence, package
matches, aliases and architecture semantics are still validated by Smelt.

## Breaking-change migration

This section covers the 0.1.x to 0.2.0 configuration migration. For upgrading to
0.3.0, including JSON reports and installation pins, see [Upgrading Smelt](upgrading.md).

Run `smelt config migrate` to preview the upgrade. Check the
[rule mapping](https://github.com/mathisarends/smelt/blob/main/docs/proposals/rule-catalog.md) before merging old exceptions.
The following table covers switches removed in earlier releases.

| Removed setting | Explicit rule |
| --- | --- |
| `ordering.enabled` or an implicitly activating `ordering` object | `layout/definition-order` |
| `instance_assignments: separate` | `idioms/bundled-instance-assignment` |
| `member_visibility: private-when-internal` | `visibility/prefer-private-symbol` |
| `static_methods: module-functions` | `layout/misplaced-static-helper` |
| `tests.forbid_private_imports` | `tests/private-access` |
| `tests.forbid_string_patch_targets` | `tests/string-patch-target` |
| `tests.require_assertions` | `tests/missing-outcome-check` |
| `tests.require_non_vacuous_assertions` | `tests/vacuous-assertion` |
| `tests.review_test_deadlines` | `tests/unbounded-wait` |
| `tests.review_case_loops` | `tests/independent-case-loop` |
| `tests.review_async_mock_assertions` | `tests/missing-await-assertion` |
| `tests.review_test_only_public_functions` | `visibility/prefer-private-symbol` |
| `tests.review_test_only_public_attributes` | `visibility/prefer-private-symbol` |

Former names `definition-order`, `prefer-private-module-function`,
`missing-test-assertion`, `vacuous-test-outcome`, `test-deadline`,
`independent-test-cases` and `async-mock-call-only` are replaced by the canonical
names above, consistently in rule configuration, `explain`, findings and reports.
The experimental `preset` field and `init --preset` are removed. Public Python rule
classes also use these concepts, such as `PublicDefinitionsFirst`,
`TestWithoutOutcomeCheck` and `AsyncMockWithoutAwaitCheck`.
The enriched Python schema entry point is
`smelt.engine.schema.config_json_schema()`; the config-model layer no longer
exports a catalog-aware schema function.

Visibility and test-quality checks remain static review aids. A public helper
without observed external use can still be a supported external API. Preserve
intentional exports and review callers before renaming; Smelt does not rename
APIs or extract helpers automatically. A clean check does not prove test quality.
