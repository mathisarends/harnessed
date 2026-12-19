# Package APIs and source conventions

## Project-wide options and package overrides

Source conventions are defined once. Set an option directly under `style`
to apply it to the whole project, and in a style override to apply or override
it for matching packages. The closest style override that sets an option wins, then
`style`, then the built-in default:

```yaml
style:
  future_annotations: when-needed
  dataclass_options: [slots]
overrides:
  legacy:
    match: app.legacy
    style:
      dataclass_options: []
```

Setting an option enables its rule:

- Under `style` an option applies to the whole project; under
  `overrides` it applies to the matching packages. So
  `dataclass_options: [slots]` checks `modeling/missing-dataclass-option`
  without a `rules` entry.
- An option that has a default in the table below and is set only in a style
  override enables its rule in that override's packages. Name the rule in the
  project `rules` to check the default everywhere else.
- A rule also runs without its option when `rules` or `--select` names it.
  Where no option is set, the built-in default applies.
- A `rules` entry sets the severity. `off` always wins, including in a style
  override's `rules`.
- `ordering` configures `layout/definition-order`, but the rule is enabled
  through `rules` like any other fixed pattern.

| Option | Rule | Default when the option is unset |
| --- | --- | --- |
| `imports` | layout/import-style-convention | none; nothing is checked without a style |
| `reexports` | api/reexport-convention | `all` |
| `module_import_exemptions` | complexity/excess-module-imports | `[facades, composition_root]` |
| `module_docstrings` | layout/module-docstring-convention | none |
| `comments` | [layout/forbidden-comment](rules/layout/forbidden-comment.md) | none |
| `docstrings`, `docstring_readers` | [layout/forbidden-docstring](rules/layout/forbidden-docstring.md) | none |
| `attribute_docstring_readers` | [layout/forbidden-docstring](rules/layout/forbidden-docstring.md) | `docstring_readers` |
| `future_annotations` | typing/forbidden-future-annotations, typing/redundant-future-annotations | none |
| `private_modules` | layout/module-name-convention | none |
| `forbidden_class_affixes` | [modeling/forbidden-class-affix](rules/modeling/forbidden-class-affix.md) | `[Base]` |
| `public_attribute_boundary` | visibility/prefer-private-symbol | `class` |
| `private_attribute_boundary` | visibility/foreign-private-access | `module` |
| `type_dispatch` | idioms/prefer-match-type-dispatch | none |
| `navigation` | complexity/excess-attribute-depth | none |
| `str_enum_values` | modeling/str-enum-value-convention | `explicit` |
| `dataclass_options` | modeling/missing-dataclass-option | none |
| `bases` | modeling/prefer-project-base-class | none |
| `third_party_reexports` | api/prefer-facade-import | none |
| `errors` | modeling/prefer-domain-exception | none |

[complexity/excess-attribute-depth](rules/complexity/excess-attribute-depth.md) only accepts namespace evidence it can read in analyzed
code. `navigation` declares it for code Smelt cannot analyze, using the qualified
names the project imports:

```yaml
style:
  navigation:
    # Every attribute of an SDK client is a domain API: client.target.close_target()
    namespace_types: [cdpify.CdpClient]
    # State(Counts) and needs(Service) return an instance of their first argument
    instance_factories: [framework.State, framework.needs]
```

With `instance_factories`, a class attribute `_state = State(Counts)` or a
constructor assignment `self.state = State[Counts](https://github.com/mathisarends/smelt/blob/main/docs/Counts)` has the type `Counts`,
so the record and container rules apply to it. A service made by `needs(Service)`
stays a collaborator.

`architecture.packages` sets `required`, `public`, `min_imports_to_bundle`,
`min_importers_to_export` and `count_tests`. Use `overrides` for
conventions and package-level `rules`. Top-level `rules` set project-wide
severities. `smelt context` shows the source of each effective option.

## Limits

Rules that count something take their limit as `max` in their own `rules`
entry rather than as a `style` option:

```yaml
rules:
  complexity/excess-positional-parameters: {severity: warning, max: 3}
overrides:
  legacy:
    match: app.legacy
    rules:
      complexity/excess-positional-parameters: {max: 6}
```

An entry in a style override's or workspace member's `rules` may set only
`max`: it keeps the severity inherited from the enclosing scope and refines the
limit for those files. A `max` without a severity where no enclosing scope
enables the rule is a configuration error. Families and `ALL` take no `max`.

| Rule | Default `max` |
| --- | --- |
| [complexity/excess-module-imports](rules/complexity/excess-module-imports.md) | 20 |
| [complexity/excess-positional-parameters](rules/complexity/excess-positional-parameters.md) | 5 |
| [complexity/excess-boolean-terms](rules/complexity/excess-boolean-terms.md) | 5 (minimum 1) |
| [complexity/excess-boolean-nesting](rules/complexity/excess-boolean-nesting.md) | 1 |
| [complexity/excess-comprehension-steps](rules/complexity/excess-comprehension-steps.md) | 1 (minimum 1) |
| [complexity/excess-constructor-decisions](rules/complexity/excess-constructor-decisions.md) | 2 |
| [complexity/excess-constructor-parameters](rules/complexity/excess-constructor-parameters.md) | 8 |
| [complexity/excess-private-definitions](rules/complexity/excess-private-definitions.md) | 12 |
| [tests/excess-patches](rules/tests/excess-patches.md) | required; project-wide only |
| [docs/excess-instruction-words](rules/docs/excess-instruction-words.md) | required; project-wide only |

## Source conventions

Two independent hints review conditions in production code. Enable either
rule in the project or a package override.

```yaml
rules:
  complexity/excess-boolean-terms: {severity: hint, max: 5}
  complexity/excess-boolean-nesting: {severity: hint, max: 1}
```

In `a and (b or (c and d))`, four terms form a condition with two operator
switches on the path to `d`. Only the nesting rule reports it at these limits.
In `(a or b) and (c or d)`, each path switches once. Parentheses and `not`
keep related terms together. A long sequence of identical operators has
zero switches.

When a group of terms answers a separate question, give that decision a
name. Keep a call such as `can_retry()` behind its original guard so it
still runs only when needed. Both rules leave rewrites to the author.

Opt-in [complexity/inline-call-argument](rules/complexity/inline-call-argument.md) reviews
three kinds of direct call arguments: awaited results (`await`), list, set and
dict comprehensions (`comprehension`) and builtin `all`, `any`, `max`, `min`,
`sorted` or `sum` reductions of a generator (`aggregate`). Enable
`rules: {complexity/inline-call-argument: hint}` to ask for named intermediate
values before construction or consumption. All three forms share one
severity. A package override can adjust or disable the entire review.

Unlike complexity/excess-comprehension-steps, comprehensions include simple mappings: the concern is separating
calculation from the consuming call. Generator expressions passed directly,
starred arguments and conditionally or repeatedly evaluated expression contexts
are excluded; a reported reduction is named as a whole so its generator stays
lazy. Each finding carries its `kind` in the machine-readable payload. No
automatic rewrite is performed; preserve callable lookup and argument evaluation
order when extracting a variable.

Opt-in [complexity/inline-constructor-receiver](rules/complexity/inline-constructor-receiver.md) reviews
direct calls such as `PointerTools().tool(...)`. To require a named instance
before the method call, enable
`rules: {complexity/inline-constructor-receiver: warning}`. It checks call
statements, assignments and returns in production code, using same-module class
declarations or class-like import names as evidence.

Opt-in [visibility/prefer-private-symbol](rules/visibility/prefer-private-symbol.md) reviews
public data attributes whose observed use stays within the owning class. Set
`public_attribute_boundary: module` under `style` or in a style override to
enable the rule and also treat reads and writes by same-module helpers or other
classes as internal. Set `class` in a closer override to use the class boundary
there. A possible access from another production module preserves visibility,
as do explicitly exported classes. The same boundary applies to test-only reads.

Opt-in [visibility/foreign-private-access](rules/visibility/foreign-private-access.md) complements
Ruff SLF001 with statically resolved ownership. Enable
`rules: {visibility/foreign-private-access: warning}`. Imports and module-qualified
reads of another module's private symbols (`kind: symbol`) are reported, as are
known reads, writes, calls, updates and deletes of private members owned by
another module (`kind: attribute`); same-module cooperation, direct
own/inherited receiver accesses and dunders are allowed. Tests remain the
responsibility of tests/private-access. Unresolved receivers are skipped.
`private_attribute_boundary` defaults to `module`; `package` permits
attribute cooperation within the same immediate Python package, including its
initializer. Private module symbols always use the module boundary.
Subpackages remain separate boundaries. Set the option under `style` or in a
style override, and `smelt context` shows the effective value.
No automatic rewrite is performed. Review the documented inference limits before
depending on the review as an error gate.

Opt-in `complexity/excess-comprehension-steps` reviews list, set, dict and generator
comprehensions with multiple iteration or decision steps. Enable
`rules: {complexity/excess-comprehension-steps: hint}`; a `max` (default 1)
in the entry, or in a style override's entry, permits intentional flattening,
for example in one package. Simple filters and conditional elements with names, attributes
or constants on both branches remain valid. See [complexity/excess-comprehension-steps](rules/complexity/excess-comprehension-steps.md) for the
exact triggers and repairs that preserve generator laziness.

Opt-in `complexity/excess-constructor-decisions` reviews decision nodes in `__init__` and
`__post_init__`. Enable `rules: {complexity/excess-constructor-decisions: hint}`
and set its `max` (default 2) there or in a style override's entry. Zero forbids counted decisions. A single fallback or guard remains valid at the default threshold;
nested helper bodies are excluded. See [complexity/excess-constructor-decisions](rules/complexity/excess-constructor-decisions.md) for the exact
counting rules and repairs that preserve initialization behavior.

Opt-in [complexity/excess-private-definitions](rules/complexity/excess-private-definitions.md) reviews modules with
many private supporting definitions. Enable `rules: {complexity/excess-private-definitions: hint}`.
Its `max` (default 12, zero allowed), in the entry or in a style override's
entry, sets the limit for that scope.
Private classes, sync/async functions and PEP 695 type aliases directly in the
module body count once per kind and name. Private uppercase assignments with values
are listed separately and never contribute to the limit. Imports, methods,
nested/local and guarded definitions, dunders and ordinary assignment-style type
aliases are excluded. A few models beside their consumer remain valid; even a
larger cohesive model tree or parser can be intentional. Review the listed
definitions for cohesive groups, carrying constants and validators with them and
preserving import direction and visibility. No groups or safe moves are inferred;
there is no automatic rewrite or required `models.py` filename.

Choose canonical configuration filenames once per project:

```yaml
style:
  file_naming:
    yaml_extension: yaml        # yaml or yml, without a dot
    compose_basename: compose   # compose or docker-compose
```

[layout/file-name-convention](rules/layout/file-name-convention.md) reports files that use another YAML extension or
Compose basename, with one finding per file that lists every correction. The two
policies are independent: omitting either allows both spellings for that part of
the name.
No separate `rules` entry is needed; use one to adjust severity or disable a check.

Checks cover lowercase `.yaml` and `.yml` files below the directory containing
the Smelt configuration, including that configuration, `.github/workflows` and
deployment directories outside Python source roots. Tool/cache directories and
`project.exclude` paths are skipped. Dotted Compose variants such as
`docker-compose.override.yml` retain their variant; custom names such as
`stack.yaml` are not classified as Compose files. File contents are not parsed.

Findings give the expected path. Rename deliberately, resolve existing target
files and update references in CI, scripts, `extends` and `docker compose -f`
arguments. Smelt does not rename files or update references automatically.
Use reasoned `ignore.paths` entries for required external filenames.
`smelt context` includes the declared filename policy; path-scoped, changed and
staged checks apply to these files too.

The [pre-commit benchmark](https://github.com/mathisarends/smelt/blob/main/docs/agent-workflow.md#canonical-configuration-filenames)
records the additional cost with 1,000 YAML files, including complete hook timings.

Prefer private module functions for class-internal static helpers by enabling:

```yaml
rules:
  layout/misplaced-static-helper: warning
```

`smelt check --select layout/misplaced-static-helper` reviews helpers such as `_build_match_clause` and
`_created_at_sort` when they need no instance or class state. Findings include a
collision-free `suggested_name`, the destination module, observed internal
references and `automatic_extraction: false`. Move the helper deliberately and
update its class-qualified callers. Decorated, inherited or subclassed classes
and external static APIs are conservatively retained. A missing finding in those
cases does not mean the rule is inactive; inspect its documented scope with
`smelt explain layout/misplaced-static-helper`.

To bundle a facade import with its implementation imports, set a package API
threshold explicitly:

```yaml
architecture:
  packages:
    application-api:
      match: backend.features.*.application
      min_imports_to_bundle: 2
```

api/excess-package-import-paths reviews `from ...application import PasswordHasher` alongside
`from ...application.errors import AccountAlreadyExistsError`. Its JSON finding
includes `proposed_exports` for missing static re-exports, or `blocked_exports`
and a `cycle` witness when the proposed facade edges close a known runtime cycle.
After reviewing the exports, callers can import both names from `application`.
Other APIs such as `auth.domain.validation` do not contribute to this threshold.
No source is rewritten. `no-cycle-found` describes the explicit runtime import
graph and does not prove package initialization or dynamic imports safe.

Declare a repeated structure or public interface under `architecture.packages`.
Package APIs apply to Python packages matched by a dotted pattern, independently of feature or layer
names. A whole-segment `*` in `match` selects one package segment.

```yaml
architecture:
  packages:
    feature-shape:
      match: app.features.*
      required: [application.api, domain]
      public: [application.api]
    library-api:
      match: toolkit
      required: [models]
      public: ['.']
```

This requires every matching feature to contain an `application.api` module or
package and a `domain` module or package. Callers outside that feature may import
only `application.api`. Internal code may use its own implementation modules.
`toolkit` exposes its package facade; `toolkit.models` remains private to outside
callers, while the facade can deliberately re-export symbols from it.

- `required` contains exact relative dotted module names. Namespace packages and
  split source roots work too. Excluded files do not fulfill a package requirement.
- `public` entries are relative module patterns. `'.'` means the matching package
  itself; `api` exposes exactly that module/package, and `api.**` deliberately
  exposes that subtree. Each pattern must match analyzed code. Omit `public` to
  check structure only; `public: []` closes the package to outside imports.
- Package APIs are additive. An import must satisfy every applicable interface.
  Wiring and composition roots follow the same interface rules. Existing layer
  and feature restrictions still apply, and public entries do not classify code
  into architecture roles or grant cross-feature access.
- api/missing-required-module reports missing required modules or public entry points. A `match`
  pattern selecting no analyzed package is a configuration error. api/forbidden-module-import reports
  private imports, including explicit module-valued aliases through facades;
  intentional symbol re-exports through a public entry point are permitted.
- These are static module policies. They do not check `__all__`, arbitrary
  attribute access, dynamic loading, symbol-level visibility, or behavior. Module
  presence alone does not establish a useful implementation; choose required modules
  that reflect an intentional design, rather than creating empty template files.

`smelt context` shows the applicable package APIs, including required/public
modules, missing entries and the visibility of the target module. Check JSON includes
resolved package policies under `coverage.contracts`. `smelt explain api/forbidden-module-import`
and `smelt explain api/missing-required-module` describe the rules.

## Positional parameter limits

Make later arguments keyword-only for the whole project, or for one package
with a style override.

```yaml
rules:
  complexity/excess-positional-parameters: {severity: warning, max: 3}
overrides:
  named-arguments:
    match: app.api
    rules:
      complexity/excess-positional-parameters: {max: 2}
```

[complexity/excess-positional-parameters](rules/complexity/excess-positional-parameters.md) reports definitions accepting more than that limit:
`connect(user_id, run_id, tab_id)` becomes
`connect(user_id, run_id, *, tab_id)` and callers supply `tab_id=...`.
Zero requires all ordinary parameters to be keyword-only. `self`/`cls`, variadic
arguments, dunders, overload/override definitions and tests are exempt.
Enabling complexity/excess-positional-parameters without a `max` uses a limit of 5; the closest style
override's `max` wins.
`smelt context` exposes the effective limit, including for planned paths.
Update every caller and partial application; keep externally dictated callback
signatures with a reasoned local exception. There is no automatic rewrite.

## Aliases, delegates and annotation records

These reviews are independent and opt-in:

```yaml
rules:
  visibility/redundant-private-delegate: hint
  idioms/redundant-name-alias: hint
  typing/prefer-unquoted-annotations: hint
  modeling/anonymous-tuple-record: hint
  modeling/anonymous-dict-return: hint
overrides:
  reports:
    match: app.reports
    rules:
      typing/untyped-dict-return: warning
      typing/untyped-dict-field: warning
```

[visibility/redundant-private-delegate](rules/visibility/redundant-private-delegate.md) reviews methods that only forward unchanged arguments
to one exclusive private helper. [idioms/redundant-name-alias](rules/idioms/redundant-name-alias.md) reviews module-level
aliases that only repeat a class or function name. Review external consumers,
decorators and framework contracts before inlining or removing an alias.

[typing/prefer-unquoted-annotations](rules/typing/prefer-unquoted-annotations.md) reviews quoted annotations. With the annotations future
import or a declared Python 3.14+ minimum, remove redundant quotes; on older
targets, consider the future import first. Verify runtime annotation consumers
such as Pydantic and dependency injection. A package that forbids future
annotations keeps quotes before 3.14. Runtime strings, `Literal` values and
`Annotated` metadata are excluded.

[modeling/anonymous-tuple-record](rules/modeling/anonymous-tuple-record.md) suggests named records for fixed tuple types with
repeated element types or at least three fields. Prefer a `NamedTuple` or frozen
dataclass when field names clarify a record's meaning. Composite mapping keys,
source spans and version pairs may intentionally retain tuple semantics. The
rule also reads the parameters of a project's own `__init__`, such as
`reconnect_backoff: tuple[float, float]`, and names the parameter. It excludes
variable-length tuples, two distinct element types, quoted annotations, other
dunder methods and override/overload signatures.

[modeling/anonymous-dict-return](rules/modeling/anonymous-dict-return.md) reviews returned dictionary literals with at least
three distinct fixed string keys, including a local record assigned shortly
before its return. A standalone call such as `save_user(user)` can intervene.
The check stops at control flow and direct mutations. Serializers such as
`to_json` and `to_dict` stay quiet. Set `rules.modeling/anonymous-dict-return.min_keys` to
change the threshold for a project or package. Keep dynamic lookups such as
`dict[UserId, User]` and preserve external representations.

[typing/untyped-dict-return](rules/typing/untyped-dict-return.md) reads the
declared result instead of the literal: `dict[str, Any]`, `dict[str, object]` or
a bare `dict`, also inside a list or union and behind a project alias. JSON and
schema code returns such dictionaries by nature, so enable the rule in the
`overrides` of packages that should work with named records. Parameters are not
reported.

[typing/untyped-dict-field](rules/typing/untyped-dict-field.md) reports the same
types in the fields of dataclasses, Pydantic models and other records, so that a
dictionary does not move from a result into a field. Declare JSON whose keys
someone else decides, such as the arguments of a tool call, as
`dict[str, JsonValue]`.

[typing/prefer-named-mapping-key](rules/typing/prefer-named-mapping-key.md)
reviews the keys instead of the values. `dict[str, RunSummary]` in three or more
modules does not say whether the string is a run ID or a job name. If the
mappings share one key, declare `type RunId = str` once and use
`dict[RunId, RunSummary]`. Keep separate names for separate indexes.

These rules skip tests and perform no automatic rewrite. Read each rule's
scope and valid counterexamples before deciding on a repair.

## Records read from string keys

```yaml
rules:
  modeling/excess-literal-key-lookups: hint
```

[modeling/excess-literal-key-lookups](rules/modeling/excess-literal-key-lookups.md)
reports a call that fills at least three named arguments with `get()` reads of
at least three fixed keys of one mapping:

```python
PowerMeter(
    power_key=key_of(found.get("power")),
    energy_key=key_of(found.get("energy")),
    voltage_key=key_of(found.get("voltge")),  # None, and no check notices
)
```

Name the keys once where the input is decoded, for example with
`PowerFeatures.model_validate(found)`, and read `features.voltage`. Keep which
inputs qualify, unknown keys, aliases, defaults and the order of `or`
alternatives as they are.

The name must be known to hold a mapping through an annotation, a dict display,
comprehension or constructor, or a loop over a typed `.items()` or `.values()`.
`found["power"]` is not counted, because it raises on a misspelled key. An
adapter that is the only place an external format with optional keys is read is
a case for review: check the spelling against the format and suppress the
finding with a reason.

## Parallel mapping fields

```yaml
rules:
  modeling/parallel-mapping-fields: hint
```

[modeling/parallel-mapping-fields](rules/modeling/parallel-mapping-fields.md)
reports mapping fields of one class that a method uses with the same key when
every method that changes one of them changes the others in the same ways:

```python
self.values[key] = value
self.updated_at[key] = at
```

If the entries share a lifetime, store one record per key, such as
`self.readings[key] = Reading(value, at)`, so a later change cannot leave a
stale entry behind.

Fields that change differently stay quiet: a cache and its requests in flight,
a table of locks filled with `setdefault`, or an index that only one method
updates. The rule does not see changes made from another class, and it cannot
prove that the fields form one record. Keep independent caches and secondary
indexes separate and suppress the finding with a reason.
[modeling/parallel-record-fields](rules/modeling/parallel-record-fields.md)
reviews sequences paired with `zip`.

## Records and keyword arguments

Choose a frozen dataclass for an internal value, a Pydantic model for input
validation or a `TypedDict` for an API that requires a mapping. A package that
owns validated inputs can review explicit `TypedDict` declarations with
[pydantic/prefer-model](rules/pydantic/prefer-model.md). It works with both class and functional declarations.
Use [modeling/prefer-project-base-class](rules/modeling/prefer-project-base-class.md) separately to enforce a project model base.

```yaml
rules:
  typing/implicit-keyword-contract: warning
  idioms/conditional-dict-unpacking: error
overrides:
  validated-inputs:
    match: app.inputs
    rules:
      pydantic/prefer-model: hint
```

- [typing/implicit-keyword-contract](rules/typing/implicit-keyword-contract.md) reviews signatures with an unannotated `**kwargs`
  or a value type of `Any` or `object`. Prefer keyword-only parameters or
  a named options model. The same rule reviews a local dictionary such as
  `options = {"retries": 3}` used only in the following `connect(**options)`.
  Prefer `connect(retries=3)`. It also reports any other `**` into a project
  function or class that declares all its parameters, such as
  `Entry(**text.model_dump())` or `Request(**json.loads(line))`: pass the fields
  by keyword or validate raw data with `model_validate`. A mapping typed as a
  `TypedDict`, library callees, callables chosen at run time and callees with
  an open `**kwargs` of their own stay quiet. Ruff PIE804 covers literals
  passed directly with `**`.
- [idioms/conditional-dict-unpacking](rules/idioms/conditional-dict-unpacking.md)
  reports a dictionary containing `**(fields if enabled else {})` once. Preserve
  the difference between missing fields and falsy values. Ordinary
  `{**defaults, **overrides}` merges are fine.

All three rules are opt-in source reviews. They skip tests and have no
automatic rewrite.

### Adopt the keyword contract on an existing API

A test double that merges `**entry: Any` into a device payload accepts
`interview_compeleted=False` as one more key, and the test runs with the old
value of `interview_completed`. List what the rule would report:

```text
$ smelt check --select typing/implicit-keyword-contract
app/testing.py
  13  client accepts arbitrary keys and values through **options -> ...
  15  **options hides which declared parameters of Client this call passes -> ...
  18  update_device accepts arbitrary keys and values through **entry -> ...
```

1. Collect the keywords that callers pass today, including tests, examples and
   documentation, with the types they use. Copying the whole signature of the
   callee can bring imports the module's layer may not use. Callers outside the
   repository need every key the callee accepts, or an announced narrower contract.
2. Declare them in a `TypedDict` with `total=False` and annotate the `**`
   parameter with `Unpack`. An omitted key stays absent, so a call without
   `interview_completed` keeps the stored value instead of writing `False`.

   ```python
   class ClientOptions(TypedDict, total=False):
       ready_timeout: float | None
       client_id: str | None


   class DeviceUpdate(TypedDict, total=False):
       interview_completed: bool
       disabled: bool


   class FakeBroker:
       def client(self, **options: Unpack[ClientOptions]) -> Client:
           options.setdefault("ready_timeout", 2.0)
           return Client(transport=self, **options)

       def update_device(
           self,
           name: str,
           *,
           exposes: Sequence[Payload] | None = None,
           **entry: Unpack[DeviceUpdate],
       ) -> None: ...
   ```

   The definitions and the forwarding call are now quiet, and existing callers
   keep their keyword arguments.
3. Run the type checker: `interview_completed=True` passes and
   `interview_compeleted=False` fails with `Unexpected keyword argument`.
   `Unpack` adds no validation at run time.
4. Pass a malformed or unknown wire field through a named parameter such as
   `raw: Payload | None = None`, not through the keyword contract. For a small
   fixed API, keyword-only parameters are simpler than a `TypedDict`.
5. Enable the rule with `rules: {typing/implicit-keyword-contract: warning}`.
   `smelt context app/testing.py --guide` then lists it under `Expected:`:
   "Declare accepted keywords explicitly and pass arguments by name instead of
   unpacking a mapping".

## Module names without private prefixes

Require descriptive module/package names while keeping private helpers inside
them:

```yaml
overrides:
  module-names:
    match: app
    style:
      private_modules: forbid
```

`layout/module-name-convention` rejects `_service.py`, `_internal/` and other
underscore-prefixed module/package names, including double-underscore names.
Python's special `__init__.py` and `__main__.py` files are allowed; arbitrary names
such as `__service__.py` are still checked. This exception applies to files, not
dunder-named package directories.

Use `service.py` with public entry functions and `_helper` functions instead.
The rule checks names independently of exports: a private-prefixed module is
still a finding when it declares `__all__` or its symbols are re-exported. Function,
method, class and attribute names are unaffected. This naming convention does
not change the public entry points declared under `architecture.packages`.

Omitting `private_modules` adds no naming policy. A more specific package can set
`private_modules: allow`; contradictory policies on the same concrete package
are config errors. Existing reasoned `ignore` entries can cover individual legacy
modules. Excluded source and test directories follow the normal analysis scope.
Namespace packages and split import roots are supported, with one finding per
offending logical package rather than duplicate findings for its portions.

`context` exposes the effective convention as `naming_policy`, including planned
files. Check JSON includes it in `coverage.contracts`. Rename deliberately and
update imports and facade exports; Smelt never renames files or symbols itself.

## Separate instance attribute assignments

To keep field initialization readable, opt into `idioms/bundled-instance-assignment`:

```yaml
overrides:
  instance-fields:
    match: app
    rules:
      idioms/bundled-instance-assignment: error
```

This reports `self.log, self.control = log, control` and chained assignments such
as `self.log = self.control = value`. Prefer:

```python
self.log = log
self.control = control
```

The rule checks assignments writing multiple direct attributes of an instance
method's first positional parameter, including differently named receivers and
async methods. Local unpacking stays valid. Mixed unpacking with only one direct
instance target is allowed; nested object attributes and assignments in nested
helper bodies are outside the check. Nested classes use their own receiver.
Recognized static/class methods are excluded; arbitrary decorator and assignment
aliases are not inferred. Only analyzed production modules are covered.

The closest package rule wins; `rules: {idioms/bundled-instance-assignment: off}` exempts
a package. Effective rule severities appear in `context`, including planned modules.
This is an optional readability convention. There is no autofix: parallel
assignment, properties, swaps and unpacking failures can change behavior when
split. When unpacking a computed pair, consider unpacking into locals first and
then assigning each field while preserving evaluation timing.

## String vocabularies shared through a Literal alias

```yaml
rules:
  modeling/prefer-str-enum-alias: hint
```

[modeling/prefer-str-enum-alias](rules/modeling/prefer-str-enum-alias.md) reports
an alias such as `type ExportState = Literal["queued", "running", "finished"]`
once, at its definition. One production module must supply a string from the
alias as a parameter default, an annotated assignment or a direct return
from a function annotated with the alias. Another production module must
compare a parameter of that type with a different value from the alias.
A membership test or a single `case` with alternatives only counts if it
selects a proper subset of the alias with known string literals. Checking
the entire set just validates the input. Separate cases can still cover all
values together.

For example, a field default of `"queued"` in a worker and a check of
`state == "finished"` in a view qualify. Comparisons alone stay quiet, even
when several modules use the alias in annotations. The first two locations
show the comparison and the source of a value. Imports and re-exports are
resolved, so two aliases with the same name stay separate. If the project
owns the values, name them in a `StrEnum` and let producers, events and
consumers refer to its members.

The rule cannot tell that a plain `state: str`
field carries the same values, and it does not find raw comparisons that remain
after a migration. Review both by hand. It also cannot tell who defines the
values. Keep the alias for a library or protocol contract, such as key names or
cookie attributes. An alias that
repeats the values of an existing `StrEnum` is left to
`typing/literal-duplicates-enum`.

## A fixed set of string values

```yaml
rules:
  typing/prefer-narrow-string-parameter: hint
```

[typing/prefer-narrow-string-parameter](rules/typing/prefer-narrow-string-parameter.md)
reports a private method that compares a `str` parameter with string literals
when every call passes it one of at least three distinct literals, such as
`_move("OPEN")`, `_move("CLOSE")` and `_move("STOP")`. A typo like `"OPNE"`
type-checks and takes the wrong branch. Annotate the parameter with
`Literal["OPEN", "CLOSE", "STOP"]`, or with a `StrEnum` when other code shares
the values, and keep the serialized strings.

The calls only sample the contract. The rule therefore stays quiet when a call
passes a variable, relies on the default or unpacks arguments, and when the
method escapes as a value, is reached from outside its class or belongs to a
class that another class derives from. Public methods are not reported: they
often accept open input such as device-defined modes.

```yaml
rules:
  modeling/prefer-str-enum-dispatch: hint
```

[modeling/prefer-str-enum-dispatch](rules/modeling/prefer-str-enum-dispatch.md)
reports branches that compare one name or attribute chain with at least three
distinct string literals: an `if`/`elif` chain, consecutive `if` guards that
return, raise, continue or break, or a `match` statement with string literals
in at least two cases. One case accepting all values together stays quiet.
The same root package must provide one of the following pieces of evidence.

- Exactly one `StrEnum` contains all the values. It must be local or already
  available through a direct, unconditional module-level import of the type or
  its module. Multiple matches, missing imports and imports blocked by layer,
  feature, composition, importer or package rules end the search.
- Another function or module dispatches on the same set, in any order.
- Calls in a different module pass every value at the same
  positional argument of the same dotted name in one module and class scope.
  Plain strings and paths such as `f"{base}/bridge/state"` with a common base
  count separately. Matching names do not prove that the callees are identical.

Dispatches on the same set of values in one module share a single hint.
It points to the first dispatch and lists the other lines in source order.
Different modules keep their own findings because import permissions and
rule settings can differ.

A decoder that checks
`relative == "bridge/devices"` while a publisher spells the same topic drops a
misspelled message into its fallback branch without an error. Name the
recognized values in a `StrEnum` next to the protocol that owns them, and
compare with its members. Keep `relative: str` and the fallback branch when the
input stays open. A member compares equal to its string. When a project
`StrEnum` already holds every compared value, the hint names it.

A run of guards ends at any other statement, test or subject and at a guard
that can fall through. Prefix, suffix and membership tests are not counted.
Subjects annotated with a `Literal` or an enum already name their values. When
both rules are enabled, a parameter that `typing/prefer-narrow-string-parameter`
reports gets only that advice. Projects whose declared minimum is older than
Python 3.11 have no `StrEnum` and are skipped.

## Type dispatch with match/case

`idioms/prefer-match-type-dispatch` suggests reviewing longer positive
`isinstance`/`elif` chains over the same simple name:

```yaml
overrides:
  event-dispatch:
    match: app
    style:
      type_dispatch:
        style: match
        min_branches: 3
```

The default threshold is three type-tested branches; it counts branches rather
than members of a type tuple/union. The closest policy wins. Use `style: allow`
for an exception and `rules: {idioms/prefer-match-type-dispatch: error}` if this convention must fail CI.
The default severity is a hint, since class-pattern equivalence needs review.

```python
match event:
    case OutputValidated() | OutputValidationFailed():
        if event.call_id is not None:
            control_calls.add(event.call_id)
    case ToolCalled() if event.call.id not in control_calls:
        calls[event.call.id] = event.call
        yield ToolStarted(event.call)
```

An independent preceding `if isinstance(event, SessionEvent): events.append(event)`
must stay independent: an event may need both observation and dispatch. An inner
body condition must not become a case guard without checking fallthrough: when
an OutputValidated event has no call ID, its original branch still consumes it.
Existing and-guards are recorded separately from body conditions.

Supported heads use the builtin isinstance or an unambiguous top-level builtins
import alias, a simple subject name and type names/dotted names/tuples/unions.
Additional and-guards are allowed. Independent if statements, mixed subjects,
negative/or tests, type factories, parameterized types, computed subjects and
unsupported branches are not combined. One hint describes the whole supported
chain; elif suffixes are not reported independently.

Checker names bound anywhere in a file are conservatively excluded unless they
are a single recognized top-level builtin import. A parameter in another function
can therefore suppress the same checker spelling for the file. Star imports and
recognized builtin-module mutations also disable detection. Assignment aliases,
dynamic namespace changes and runtime type identities are not inferred; a type
name may refer to something unsuitable for a class pattern.

There is no autofix. Match evaluates its subject once, and subclasses, custom
instance checks, guard effects and runtime type values need manual review. Declared
Python minima before 3.10 are excluded; unknown minima retain an explicit version
review requirement. JSON exposes the subject, branch types, guards and Python
target; context exposes the policy for existing and planned modules. Only analyzed
production sources are covered. Changed/debt comparisons track branch identities
and multiplicity, so an additional branch cannot hide behind an accepted chain.
See the Python reference for
[match semantics](https://docs.python.org/3/reference/compound_stmts.html#the-match-statement).

## Relative and absolute imports

Declare the style explicitly, globally for a root package or for selected
packages. This example uses absolute imports by default and relative imports
within infrastructure packages where at most one leading dot is needed:

```yaml
overrides:
  default-style:
    match: app
    style:
      imports: {style: absolute}
  adapter-style:
    match: app.features.*.infrastructure
    style:
      imports: {style: relative, max_relative_level: 1}
```

In the relative scope, `from .models import Record` is preferred over
`from app.features.users.infrastructure.models import Record`. An import requiring
`from ..domain import User` instead uses the absolute path. The limit counts
leading dots; set `max_relative_level: 2` to permit and prefer parent imports up
to two dots. Imports between different root packages and third-party/standard
library imports stay absolute. `style: absolute` requires absolute imports even
for siblings. Omitting `imports` preserves either form.

The most specific enclosing package with an `imports` policy wins. Conflicting
styles for the same concrete package are config errors. Initializers and namespace
packages use their logical package, independently of filesystem source roots.
layout/import-style-convention reports the expected form without rewriting bindings or aliases. As with
other import rules, `architecture.import_graph.type_checking` controls guarded imports.
Ruff's [TID252](https://docs.astral.sh/ruff/rules/relative-imports/) already covers
forbidding parent-relative imports; Smelt additionally checks the preferred form
under these style overrides.

## Re-export spelling in package initializers

Set `style.reexports` and enable [api/reexport-convention](rules/api/reexport-convention.md) to check package
initializers. `all` uses ordinary imports and an explicit list of public names.

```python
from .models import Event

__all__ = ["Event"]
```

`alias` marks the re-export at the import. Keep `__all__` where callers depend
on its precise runtime contents, including for star imports.

```python
from .models import Event as Event
```

A package can choose a different style or allow either spelling when maintaining
an exact runtime export list. `smelt context app.plugins` shows the effective
value and the reason for the override.

```yaml
style:
  reexports: alias
overrides:
  plugin-registry:
    match: app.plugins
    style:
      reexports: {value: allow, reason: Plugins are discovered via __all__.}
```

The rule uses direct, unambiguous import bindings. Real renames such as
`from .models import Event as PublicEvent` can use `__all__` in either style.
Selecting api/reexport-convention directly uses `all` wherever the project has set no convention.

Enable [api/foreign-reexport](rules/api/foreign-reexport.md) to review re-exports from other project packages.
Declared composition roots and wiring modules are exempt. Check supported import
paths before moving a public re-export.

## Suggestions to bundle implementation imports

For total coupling across all project packages, configure
[complexity/excess-module-imports](rules/complexity/excess-module-imports.md):

```yaml
rules:
  complexity/excess-module-imports: {severity: hint, max: 20}
style:
  module_import_exemptions: [facades, composition_root]  # default; [] checks both
overrides:
  core:
    match: app.core
    rules:
      complexity/excess-module-imports: {max: 12}
```

The entry's `max` sets the limit, and the closest style override's `max`
refines it for its packages. Enabling the rule or selecting it with `--select`
without a `max` uses a limit of 20. `module_import_exemptions` without an
complexity/excess-module-imports entry in `rules` is a configuration warning.
Counts include direct internal imports across every root package, follow
`architecture.import_graph.type_checking`, and retain facade paths without following
re-exports to definitions. Repeated imports count once. Standard-library and
third-party imports never count. Package initializers and declared composition
roots are exempt unless `module_import_exemptions` removes that exemption globally
or in a style override. `[]` disables both exemptions. This design review has no
automatic rewrite: split cohesive responsibilities or review deliberate facades
and their import cycles.

Several imports from the same package can suggest a missing public facade:

```python
from app.features.users.application.get_user import GetUser
from app.features.users.application.update_user import UpdateUser
from app.features.users.application.delete_user import DeleteUser
```

Enable an advisory threshold on the package that would own the common API:

```yaml
architecture:
  packages:
    application-api:
      match: app.features.*.application
      min_imports_to_bundle: 3
```

api/excess-package-import-paths suggests the matching `application` package facade once one outside file
imports at least three distinct implementation modules there. Repeated imports,
multiple symbols from one module, and imports in separate callers do not inflate
the count. Imports from inside the package and symbols already exported by its
facade do not count. The threshold is configurable and disabled when omitted.

For overlapping `min_imports_to_bundle` and `min_importers_to_export` declarations matching the same
concrete package, the pattern with more literal segments wins. An exact package
match overrides a wildcard. Identical equally specific settings produce one
decision; conflicting equally specific settings are configuration errors.
These thresholds do not inherit into unmatched child packages.

After deliberately defining the exports, the caller can use a combined import
such as `from app.features.users.application import DeleteUser, GetUser, UpdateUser`.
Review dependency direction and cycles before adding exports. This is a `hint`
by default; it does not fail the usual error gate. Choose `public: ['.']` instead
to require facade-only imports regardless of their count. No facade or import is
rewritten automatically.

These package API checks also cover discovered tests and `conftest.py` under
`project.test_roots`, for example `backend/tests`. Tests are outside callers even
when their configured test root is inside the package matched by the policy. Thus
`public: ['.']` rejects deep test imports with [api/forbidden-module-import](rules/api/forbidden-module-import.md), and
`min_imports_to_bundle` reviews per-test-file fanout with [api/excess-package-import-paths](rules/api/excess-package-import-paths.md).
Production implementation imports inside the package remain allowed.

When unit tests deliberately exercise a package's internals, set
`test_access: mirrored` on its contract. A test whose `tests.mirror` path mirrors a
module inside the package then counts as inside it for api/forbidden-module-import and api/excess-package-import-paths, so
`tests/recording/test_timeline.py` may import `app.recording.capture`. Tests that
mirror another package, integration tests outside the mirror pattern and
`conftest.py` remain outside callers. The option applies per contract, so an
overlapping contract keeps its own `test_access`.

```yaml
architecture:
  packages:
    package-facades:
      match: app.*
      public: ['.']
      test_access: mirrored  # default public
```

Smelt has no policy key for other test seams. To replace a clock or a
transport, a test passes it through a constructor parameter or a public factory.
If many tests need an internal module, add it to the contract's `public` list. A
rare exception keeps a reasoned inline suppression, which stays visible in
review.

`tests.quality_exclude` only affects test-quality reviews; use ordinary reasoned
suppressions for deliberate API exceptions. Project exclusions still apply.

When the exports already exist, enable `rules: {api/prefer-facade-import: hint}`
or `--select api/prefer-facade-import`. For example, if `app.observation.__init__` directly exports
`Observe` and `Snapshot`, it suggests replacing
`from app.observation.models import Snapshot` with a package import that can join
`from app.observation import Observe, Snapshot`. Every imported name must have a
direct, unconditional public re-export; aliases and relative imports are preserved
in suggestions. Tests use the same existing-export suggestions. Internal production
imports, package initializers and uncertain exports are excluded. See
[api/prefer-facade-import](rules/api/prefer-facade-import.md).

Third-party packages are checked only when `style.third_party_reexports` (or a
style override) lists their top-level import names:

```yaml
style:
  third_party_reexports: [fastapi, pydantic]
rules:
  api/prefer-facade-import: hint
```

`from fastapi.routing import APIRouter` then becomes `from fastapi import APIRouter`.
Smelt reads the listed packages from the interpreter it runs in, so install it in
the project environment (`uv run smelt`); a package it cannot find is skipped. It
parses their initializers without importing them. Stubs (`__init__.pyi`) win over
sources, star imports count when the target declares a static `__all__`, and names
imported under `TYPE_CHECKING` count when a module `__getattr__` serves them and
`__all__` lists them, as pydantic does. Every check reads the listed package
sources again, so upgrading a dependency refreshes the findings.

To find names that are widely imported but missing from a facade, configure
[api/missing-facade-export](rules/api/missing-facade-export.md):

```yaml
architecture:
  packages:
    browser-api:
      match: app.browser
      min_importers_to_export: 3
      count_tests: false  # default; true also counts discovered test files
```

api/missing-facade-export counts distinct outside modules importing each public implementation name,
including mixed import statements that api/prefer-facade-import cannot shorten yet. It reports one
hint per name and package, anchored at the definition, with source/test importer
lists, existing re-exports elsewhere and a concrete import suggestion. Repeated
imports and aliases in one caller count once. Static re-export chains are resolved
to the defining module. Imports already using a package facade do not count as
deep coupling. Only selected source and discovered tests are visible; excluded,
unselected and external consumers are not assessed.
Other package exports and explicit `__all__` re-exports in regular modules are
listed as context, without selecting a canonical import path.

Private names and `TYPE_CHECKING`-only imports never count, even when the global
import policy includes type-checking edges. Namespace packages without an analyzed
initializer, conflicting or uncertain bindings, star exports and dynamic facade
exports recognized through `__getattr__`, dynamic `__all__`, `exec` or namespace
inspection calls are skipped. Arbitrary runtime mutation is not inferred.
Static `__all__` is respected; an existing binding excluded
from it needs only an `__all__` change. A package API that restricts access to its own
facade does not receive export suggestions. `count_tests: true` requires
`min_importers_to_export`, whose minimum is two importers.

The cycle check tests the proposed facade-to-definition dependency against the
analyzed explicit runtime import graph and reports a deterministic return path.
`no-cycle-found` does **not** establish safe initialization: dynamic imports,
implicit initializer execution and import order are outside this check. Existing
cycles can also appear in the witness. Treat the result as a design review;
frequency alone does not establish API ownership. No source or configuration is
changed, and there is no automatic facade rewrite. Once exports are
deliberately added, api/prefer-facade-import can suggest the corresponding caller imports, and
`public: ['.']` can enforce a chosen facade boundary through api/forbidden-module-import.

## Module headers and Python-version-aware annotations

Module docstrings and future imports can be governed independently:

```yaml
# Optional override of the minimum supported version, when metadata is absent:
project:
  python_version: "3.14"

overrides:
  source-conventions:
    match: app
    style:
      module_docstrings: forbid
      future_annotations: when-needed
```

Choose one canonical `module_docstrings` convention for a package:

- `require` makes layout/module-docstring-convention require a non-empty initial docstring in every
  analyzed production module, including empty files, `__init__.py` and `__main__.py`.
  Empty/whitespace-only strings, comments, later strings and class/function
  documentation do not satisfy the requirement.
- `forbid` makes layout/module-docstring-convention reject any initial module docstring, even an empty one.
  Class/function documentation and ordinary string values are unaffected.
- `allow` explicitly permits either style in a more specific package. Omitting
  the field inherits the closest explicit package policy, or adds no policy
  when none exists. Only analyzed source files are checked; separately discovered
  tests and excluded files are unaffected.

The single policy field keeps `require` and `forbid` mutually exclusive for each
module; a more specific package can deliberately choose the opposite convention.
Put file exceptions in the project policy.

```yaml
ignore:
  - rule: layout/module-docstring-convention
    paths: [src/app/compat.py]
    reason: The public API already documents the empty compatibility facade.
```

The same rule covers retaining a docstring under `forbid`. Normal suppression
checks require reasons and flag unused exceptions. Smelt never adds or removes
documentation automatically.

`future_annotations` supports three modes:

- `allow`: preserve the import, including a deliberate runtime compatibility use.
- `forbid`: typing/forbidden-future-annotations rejects `from __future__ import annotations` at any version.
- `when-needed`: typing/forbidden-future-annotations rejects it for a declared minimum of Python 3.14 or newer.
  With an earlier or unknown minimum, typing/redundant-future-annotations gives a conservative review hint for
  modules with no detected postponement need. It retains imports for unresolved
  or quoted forward references, `TYPE_CHECKING`, runtime annotation inspection,
  decorators, inherited models and unknown annotation expressions. Builtin
  generics and unions are considered with their supported Python version.

Version detection uses the nearest project's `requires-python` in
`pyproject.toml`, with an explicit `project.python_version` taking precedence.
The configured version means the **minimum supported version**. The interpreter
running Smelt and `.python-version` are not evidence that older Python releases
are unsupported. Monorepo members keep their own declared requirements; an
independent member with missing/invalid metadata stays unknown. Lower bounds are
validated with Python packaging specifiers; exclusions alone never raise the
inferred minimum. For external source roots, discovery also checks their import
root's parent; declare an override when the project boundary is otherwise unknown.

The report exposes versions, metadata provenance and uncertainty under
`coverage.python_targets`; context JSON includes `python_target` and the effective
`header_policy`, and findings explain which version was used.

Python 3.14 [defers annotations by default](https://docs.python.org/3.14/whatsnew/3.14.html#deferred-evaluation-of-annotations),
but the future import still changes their runtime representation. These are
source conventions and advisory evidence, not proof of equivalent runtime
behavior. Smelt never removes imports or documentation automatically. Verify
annotation consumers and tests before removing an import, and use an explicit
package exception where its string-based behavior is intentional.

Enable [layout/misplaced-module-logger](rules/layout/misplaced-module-logger.md) with `rules: {layout/misplaced-module-logger: warning}`
to place module-level `logging.getLogger(__name__)` assignments immediately after
imports and before constants or other code. Import-only guards such as
`if TYPE_CHECKING` can stay in the import section. Smelt reports the assignment
for manual review so initialization dependencies can be preserved.

`module_logger_name` sets the name these loggers are bound to and enables
[layout/module-logger-name-convention](rules/layout/module-logger-name-convention.md),
with or without the placement rule:

```yaml
style:
  module_logger_name: logger
overrides:
  legacy:
    match: app.legacy
    style: {module_logger_name: _logger}
```

Each module-level `logging.getLogger(__name__)` assignment under another name is
reported once at its binding. Renaming stays manual: update the references, also
in modules that import the logger, and rename an existing binding of the
configured name first. The placement fix only moves the statement. While a name
is configured, visibility/prefer-private-symbol does not suggest another one for
module loggers.

## Comments

`comments: forbid` makes [layout/forbidden-comment](rules/layout/forbidden-comment.md)
report every `#` comment in analyzed production and test modules. The rule does
not judge whether a comment is relevant. What a comment says belongs in code: a
name or type for what a value means, a test named after the reason for a special
case, a scoped `ignore` entry for an exception to a rule, an issue for open work,
and the commit message for why the code changed.

```yaml
style:
  comments: forbid
overrides:
  vendored:
    match: app.vendor
    style: {comments: allow}
```

Only comments with a fixed form, which leaves no room for prose, are not
reported:

- a comment that starts with a tool directive in that tool's syntax, such as
  `noqa: E501`, `type: ignore[attr-defined]`, `pylint: disable=...`,
  `fmt: off` or `smelt: ignore[...]`. Text after a suppression is its reason;
  text before a directive, after one that suppresses nothing (`fmt: skip`) or
  after a prefix without the directive's syntax (`# type: str`) is reported;
- a shebang or encoding declaration on the first two lines;
- a license header before the first statement whose first line starts with
  `Copyright`, `(c)`, `SPDX-` or `Licensed under`.

Links and issue references get no exception: a link would let any prose pass
beside it. Consecutive comment lines are one finding. An inline
`# smelt: ignore` does not hide a finding of this rule, because the suppression
would itself be a comment excusing the code; `meta/unused-suppression` reports
it. Put a necessary exception in the project policy, where its reason is
reviewed with the configuration:

```yaml
ignore:
  - rule: layout/forbidden-comment
    paths: [src/app/vendor/parser.py]
    reason: The vendored parser keeps its upstream comments.
```

## Docstrings

`docstrings` governs class and function docstrings with
[layout/forbidden-docstring](rules/layout/forbidden-docstring.md). Module
docstrings keep their own `module_docstrings` convention.

```yaml
style:
  docstrings: interfaces
  docstring_readers: [harnessed.tool, pydantic.BaseModel]
overrides:
  published-client:
    match: app.client
    style: {docstrings: allow}
```

- `interfaces` keeps the contract an interface states for its implementations:
  a class deriving from `typing.Protocol` with all its members, and an abstract
  class (deriving from `abc.ABC`, using `abc.ABCMeta` or declaring an
  `abstractmethod`) with its abstract methods. It reports every other class and
  function docstring in analyzed production and test modules, including the
  concrete methods of an abstract class and the classes that implement an
  interface, so the contract is written once. It also reports every string
  statement outside a docstring position, such as attribute docstrings, the
  strings after a field that Python discards; a Protocol keeps those too.
- `forbid` reports the docstrings of interfaces as well. Where
  [layout/missing-interface-docstring](rules/layout/missing-interface-docstring.md)
  is on, `forbid` is a configuration error: no code satisfies both.
- `allow` exempts a more specific package.

`docstring_readers` lists qualified decorators and base classes that read a
docstring at runtime, such as a tool decorator that uses it as the tool
description or a model base class that puts it into a JSON schema. A function
they decorate keeps its docstring, and so does a class derived from them,
directly or through project classes, including its attribute docstrings. Other
runtime readers, such as `argparse` reading `__doc__`, need a scoped `ignore`
entry or a string constant.

A library can read the class docstring but not the strings after its fields.
Pydantic, for example, puts the class docstring into the JSON schema, but reads
attribute docstrings only with `use_attribute_docstrings=True`. Set
`attribute_docstring_readers` to say which base classes read attribute
docstrings:

```yaml
style:
  docstrings: interfaces
  docstring_readers: [pydantic.BaseModel]
  attribute_docstring_readers: []
```

- Omitted, `docstring_readers` keeps attribute docstrings as well.
- A list keeps the attribute docstrings of classes derived from its bases,
  directly or through project classes. `[]` keeps none, and in an override it
  clears an inherited list.
- `docstring_readers` still decides about class docstrings and decorated
  functions. A base listed only in `attribute_docstring_readers` does not keep
  the class docstring.
- Smelt reads the bases from the source. It does not look at a model's
  configuration, so list a project base that turns `use_attribute_docstrings`
  on, such as `app.schemas.DocumentedModel`.

To migrate a package whose models carry field strings the schema never shows,
add `attribute_docstring_readers: []` and move each reported string to where the
library reads it, or delete it:

```python
# before
batch_size: int = Field(default=100, ge=1)
"""Maximum number of rows per request."""

# after
batch_size: int = Field(
    default=100, ge=1, description="Maximum number of rows per request."
)
```

## Definition order with execution dependencies

Enable `layout/definition-order` to put the public interface first while keeping
prerequisites, binding versions and runtime boundaries intact:

```yaml
overrides:
  definition-order:
    match: app
    style:
      ordering:
        module:
        - docstring
        - future-imports
        - imports
        - dunder-assignments
        - type-vars
        - public
        - private
        - main-guard
        class:
        - class-attributes
        - init
        - dunders
        - public
        - private
        constants_exempt: false
        constants_first: false
        fix: safe-only
    rules:
      layout/definition-order: error
```

The defaults are shown above. Each list must contain its categories exactly once;
module docstrings, future imports and imports form the fixed prefix, and the
main guard belongs last. Use package `rules: {layout/definition-order: off}` to exempt a package.
The closest explicit rule setting wins. Enable the check in `rules` and
configure ordering in `style` or the matching `overrides` entry.

The analyzer partitions module and directly nested class bodies into sections.
Within each section it computes a stable topological order: configured priority,
with prerequisites inheriting the priority of their dependents. Relative order
inside a category stays unchanged. Functions may refer to helpers in their bodies
before those helpers are defined. Decorators, defaults, class creation,
assignments and eagerly evaluated annotations have different timing; existing
reads and later rebindings are preserved. Unknown Python minima are treated
conservatively as eager; the future import or a declared Python 3.14+ minimum
defers annotations, while defaults remain eager.

For a declared Python 3.10+ minimum, unions of recognized, unshadowed builtin
types and `None` in function annotations are modeled without an execution barrier.
For example, `str | bytes` does not pin an otherwise movable helper on Python
3.12/3.13. Imports from `builtins`, including aliases, are recognized; other
imported or user-defined types, subscriptions and unions in defaults remain
conservative execution boundaries. Shadowing and later rebindings still preserve
definition-time reads. Modules with explicit global/nonlocal mutation declarations
or detected writes to the `builtins` module retain conservative union barriers.

On Python 3.12/3.13, keep `from __future__ import annotations` when the chosen
public-first order uses forward references. typing/redundant-future-annotations's `when-needed` policy retains
the import in that case. Without it, eager annotation dependencies take priority
over public-first order; Smelt does not require inserting a future import just
to reorder definitions. `Self` is an alternative only when a method's return
contract follows the receiver's subclass, such as returning `self` or constructing
`cls`. A method that always constructs the named base class cannot promise `Self`.

Calls, unknown decorators, imports, control flow, `TYPE_CHECKING`, mutations,
operator/protocol evaluation and unsupported generic constructs are execution
barriers. Smelt keeps them in place. Literal construction through recognized
typing TypeVar/ParamSpec/TypeVarTuple factories has a dedicated category.
Consecutive overload/implementation and property getter/setter/deleter families
remain atomic. Noncontiguous property families are pinned. Function bodies,
including classes defined inside them, are outside this ordering analysis.

`constants_exempt: true` treats private uppercase module constants like public
definitions, allowing them to remain above the interface.

`constants_first: true` puts module constants ahead of public and private
definitions:

```python
import logging

logger = logging.getLogger(__name__)

_MAX_CHUNK_SIZE = 250


def chunk_size(requested: int) -> int:
    return min(requested, _MAX_CHUNK_SIZE)
```

It covers public and private uppercase names assigned once to a literal: a string,
bytes, a number, a boolean, `None`, `...`, or a tuple, list, set or dictionary of
them. The content of a string does not matter. Constants keep their relative order
and the comments above them, and they follow the module header with `__all__` and
the type variables. They never cross an execution barrier, so a constant below the
module logger moves up to the logger but not past it.

These keep their usual category: names bound more than once at module scope or
declared `global`, class attributes, and values that read another name. A value
that runs code, such as `_DEFAULT = build_default()`, `frozenset({1})`, `-1` or an
f-string, is itself a barrier and stays in place. A definition that the eager
annotation of a constant reads moves up with it.

`constants_first` wins over `constants_exempt`, which still treats the other private
uppercase names like public definitions. The slot lists stay the same. The closest
`ordering` object applies as a whole: an override that sets another ordering option
repeats `constants_first`.

Class attributes have
their own category. `__init__`, `__new__` and `__post_init__` share the initializer
category; other dunders precede ordinary public/private methods by default.
Names use the underscore convention; ordering does not infer semantic visibility
or rename symbols. If another tool changes visibility, run it before ordering.

Plain `smelt check` is always read-only. Request fixes explicitly:

```bash
smelt check --select layout/definition-order --format json
smelt check --select layout/definition-order --fix --format json
```

The fixer applies only visible, non-suppressed, non-debt sections within the
requested scope, then checks again. `fix: off` disables writes for a package.
Changed checks operate on affected reported sections, including any existing
ordering debt in a section that also contains a new inversion. Debt pruning and
changed comparisons track inversion identities, so adding a new inversion cannot
hide behind an existing aggregate finding.

Bounded fixes move source blocks, comments and their leading whitespace together;
they preserve UTF-8/BOM, newline convention and file permissions. Each section's
rewrite must equal its approved permutation. A section nested in another
reordered section is applied after the next check of the same `--fix` run.
Use the project's formatter afterwards to normalize spacing. Symlinks, external
source roots, concurrent edits, formatter/suppression regions, tab indentation,
runtime introspection and uncertain class/decorator behavior require manual
review. A misplaced main guard or import is diagnosed but never moved across an
execution barrier automatically. These bounds do not prove arbitrary Python
reflection or hidden runtime effects equivalent; verify types and behavior.

JSON includes expected/original order, semantic inversions, fixability and reasons.
`coverage.ordering` identifies the analyzed files and barriers; `context` exposes
the effective `ordering_policy`, including planned placement. A fixable finding
carries the move as a `safe` fix; `smelt check --diff` previews it. With `--fix`,
JSON also includes `fixes` with modified files and skipped fixes with reasons. Every other rule keeps its existing behavior; no visibility or module
rename fixer is implied by this option.

## Internal public functions, methods and static helpers

Adopt visibility and helper-placement conventions per package:

```yaml
overrides:
  internal-helpers:
    match: app
    rules:
      visibility/prefer-private-symbol: warning
      layout/misplaced-static-helper: hint
  deliberate-api:
    match: app.integrations
    rules:
      visibility/prefer-private-symbol: 'off'
      layout/misplaced-static-helper: 'off'
```

[visibility/prefer-private-symbol](rules/visibility/prefer-private-symbol.md) reviews public module functions and ordinary instance
methods whose observed use stays inside their defining module or class. For
example, `emit` called or passed as `self.emit` only inside `Browser` gets a
private-name suggestion such as `_emit`. The JSON lists internal reference lines.
Members that nothing uses, apart from recursion, are left to
[complexity/unused-definition](rules/complexity/unused-definition.md), which
recommends deleting them and also covers private functions and unused classes.
Existing private-name collisions get a distinct suggested name. Explicit module
exports, decorated members and inherited/subclassed classes are preserved.
Test-only public functions use the same rule and report the observed test callers.

[layout/misplaced-static-helper](rules/layout/misplaced-static-helper.md) suggests moving an internal `@staticmethod` helper
to a private module function, such as `Browser._normalize(value)` becoming
`_normalize(value)`. It supports sync/async helpers and builtin decorator aliases;
class-namespace dependencies, inheritance, extra decorators and possible external
method accesses are excluded. Neither rule performs automatic changes.

Both named rules use the closest explicit package rule setting. They are advisory:
unknown same-named attribute access outside a class conservatively preserves its
methods, and external users or dynamic reflection cannot be ruled out. Review
the intended API before renaming or extracting a helper. `smelt context` includes
the effective policies even for planned files.

## Internal public module constants and type aliases

The same visibility decision covers module data.

The rule covers single, unconditional uppercase assignments and PEP 695
`type Alias = ...` declarations in implementation modules. It suggests reviewing
private names for data used only internally, including definitions with no observed
uses. Package initializers, static exports, imports and analyzed re-exports, test
accesses and escaped module values preserve visibility. Public signatures and
fields also preserve annotation dependencies, including quoted and transitive
type aliases: `Secret.value: SecretValue` is evidence for keeping `SecretValue`
public, not a reason to rename it automatically or require a facade export.

Rebound or shadowed names, star imports, dynamic export declarations and detected
namespace reflection are excluded. Ordinary assignment-style aliases and classes
are outside this check. Findings expose the selected roots, exclusions and
unassessed consumers through `usage_scope`; absence of observed use does not prove
an external API is unused. The closest package rule override applies. Review the
API before renaming; there is no automatic rewrite.
