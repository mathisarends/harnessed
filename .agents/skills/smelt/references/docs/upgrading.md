# Upgrading Smelt

## Upgrade with a policy package

Smelt reads a `pkg:<package>/<file>` base from the environment that runs it.
An isolated `uv tool install` cannot find the package, and
`smelt config migrate` never changes an installed package. Upgrade both in the
project environment:

1. Raise the pins of `smelt-cli` and of the policy package together.
2. Run `uv lock`, then `uv sync`.
3. Run `uv run smelt config migrate` for the project's own files, and
   continue the release steps with `uv run smelt`.

When the two do not match, `smelt check` names the package, its installed
version and the format it uses.

## Upgrade to YAML version 4

Version 3 remains supported. `smelt config migrate --write` upgrades older
files to version 3 and leaves versions 3 and 4 alone. To adopt version 4,
upgrade Smelt in development and CI and refresh your editor schema. Review
each composition of bases and project policy together. The effective version
selects the syntax **after** mappings merge and lists replace. A workspace
member inherits the root version unless it declares its own.

For example, this version 3 project checks `app` and `app.models` without
the models extra.

```yaml
version: 3
project: {root_packages: [app]}
architecture:
  layers:
    domain: {path: domain, third_party: deny}
    api: {path: api, may_depend_on: [domain], third_party: {default: deny, allow: [fastapi]}}
  optional_import_entries: [app]
  optional_imports:
    models: {entries: [app.models], imports: [pydantic_ai]}
```

The equivalent version 4 file keeps both entry points and the same permissions.

```yaml
version: 4
project: {root_packages: [app]}
architecture:
  default_third_party: deny
  layers:
    domain:
      root_path: domain
      may_depend_on: []
    api:
      root_path: api
      may_depend_on: [domain]
      third_party: {allow: [fastapi]}
  optional_imports:
    default_entries: [app]
    extras:
      models: {add_entries: [app.models], imports: [pydantic_ai]}
```

- Use `feature_path` in a feature layout and `root_path` otherwise. Keep
  existing `modules` alongside either path. For automatic assignment under
  one package, see [layer placement](architecture.md#layer-placement-and-permissions).
- Use `add_entries` to preserve the old union. An explicit `entries` list in
  v4 replaces the defaults for that extra. Setting both is an error.
- Keep each local `third_party.default` unless its value matches the shared
  default. Check that layers with no local policy still have the intended access.
- Named package and override maps, exclusion lists and cross-feature lists
  remain valid. Only list entries take several `match` targets; a named entry
  keeps one. If multiple overrides set an option on the same package,
  more literal segments win, then the later declaration. Review ties when
  moving to v4.

Compare `smelt context` for representative modules and run `smelt check`
before and after the edit. Review changes in the reported import paths and
optional entry points as well as the finding count.

## Upgrade to YAML version 3

Since 0.25.0, Smelt no longer reads version 2 of `smelt.yml`. Convert it in
the same change that raises the version. You can come directly from any release
that uses version 2; the migration also knows the rule names they had.

1. Install 0.27.0 locally, for example with `uv tool install smelt-cli==0.27.0`.
   If you extend this repository's [house policy](https://github.com/mathisarends/smelt/blob/main/policies/README.md), set
   its Git tag to `v0.27.0` together with the CLI. A project that extends
   a `pkg:` base follows [Upgrade with a policy package](#upgrade-with-a-policy-package)
   instead.
2. Run `smelt config migrate --review-v3` on the v2 project. If it stops at
   `call_argument_kinds`, replace that [setting](#inline-call-arguments) first.
   Reconcile incompatible severities and partial selections in each affected scope.
   An exception for a merged rule would cover more findings than before.
   Write the new rule name to accept that scope, for example
   `# smelt: ignore[visibility/prefer-private-symbol] -- External plugin API`,
   or remove the exception. Move blanket or file exceptions to reasoned YAML
   entries. If a debt file still records findings, keep a copy for review, then
   remove the file and its `debt` setting. The next step converts empty ones.
3. Run `smelt config migrate` to preview the changes to your local files. Use
   `smelt config migrate --write` to apply a validated conversion. It also
   updates the release in the editor schema URL. Refresh a local copy with
   `smelt config schema > .smelt.schema.json`. Anchors and `<<` merge keys
   survive; the summary names each entry the command had to write out.

   You can upgrade a shared installed policy before or after this step. The
   command reads either version and leaves the package alone, but `smelt check`
   needs the upgraded policy.
4. Run `smelt check --select meta/unused-suppression --fix` to rename the
   remaining inline exceptions. The [catalog mapping](https://github.com/mathisarends/smelt/blob/main/docs/proposals/rule-catalog.md)
   lists every former name. Then run `smelt config show --sources` and a full
   `smelt check --show-hints`.
5. Update your [hook and CI pins](integrations.md) to 0.27.0 and refresh the
   bundled agent reference with `smelt skill install --force`. Scripts that
   read JSON reports need the [new field names](#use-full-rule-names).

The [billing example](https://github.com/mathisarends/smelt/blob/main/docs/proposals/billing-v3.yml) shows the resulting layout.
Move package policies from `style.overrides` to `overrides` and put their
conventions under `style`. Set thresholds on the [rule itself](configuration.md#rule-parameters).
Declared policies activate their checks in scope. Use `rules` to select
extra reviews, change severities or disable individual checks.

## Rename the framework rules

Smelt 0.27.0 names the family of a library rule after its library.
The `frameworks` family no longer exists, and a configuration with the old names
is rejected with the new name in the message.

| Before | Now |
| --- | --- |
| `frameworks/fastapi-canon-contract-in-router` | `fastapi-canon/contract-in-router` |
| `frameworks/forbidden-settings-default` | `pydantic/forbidden-settings-default` |
| `frameworks/prefer-pydantic-model` | `pydantic/prefer-model` |
| `frameworks/prefer-secret-type` | `pydantic/prefer-secret-type` |
| `frameworks/redundant-dishka-provider` | `dishka/redundant-provider` |

1. Upgrade Smelt and a [policy package](#upgrade-with-a-policy-package) together.
2. Run `smelt config migrate` to preview and `smelt config migrate --write` to
   apply. It renames the entries under `rules`, `overrides` and `ignore` in the
   root file, its local bases and the workspace members. Comments, quotes and
   anchors stay as written.
3. Run `smelt check --select meta/unused-suppression --fix` to rename inline
   exceptions.
4. Replace a `frameworks` family entry or `--select frameworks` by hand with
   `dishka`, `fastapi`, `fastapi-canon` or `pydantic`.

Debt files need no change: recorded findings keep matching, and the next
`smelt debt` writes the new names. Reports show the new name as `code` and
`rule`, the new family as `category`, and rule pages moved to
`docs/rules/<library>/`.

## Remove project-defined rules

Smelt 0.26.0 no longer loads project-defined rules. It runs only
its built-in rules and executes no project code. A `smelt.yml` that still
declares `plugins` is a configuration error, even with an empty list.

1. Delete `plugins` from your `smelt.yml` and its local bases, and delete the
   rule modules it lists. Coming from version 2, do this before
   `smelt config migrate`, which otherwise stops at the key.
2. Remove the names of those rules, such as `acme/domain-clock`, from `rules`,
   `ignore`, `--select` and inline suppressions. Also remove a `project` family
   entry from `rules`. Smelt reports names that are left over as unknown.
3. Delete the entries of those rules from the debt file. `smelt debt` keeps
   entries of rules it does not run.
4. To keep banning a call or attribute, declare it in Ruff's
   [`banned-api`](https://docs.astral.sh/ruff/settings/#lint_flake8-tidy-imports_banned-api)
   and enable `TID251`. Exempt paths with `per-file-ignores`; Ruff does not know
   Smelt's layers. To restrict who imports a package, use
   [`architecture.importers`](architecture.md#restrict-direct-importers).

Python code can no longer import `Rule`, `calls` or `references` from
`smelt.rules`. Policies without `plugins` keep their findings and policy hash.

## Remove tests/missing-mirror-test

Smelt 0.26.0 removes `tests/missing-mirror-test` without a
replacement. Delete it from `rules` and `ignore`; until then the configuration
is rejected. `smelt config migrate` drops it from a version 2 file. Run
`smelt check --select meta/unused-suppression --fix` to delete it from inline
exceptions, and delete its entries from the debt file. Keep
`tests.layout: mirror` to check where existing tests live.

## Remove idioms/missing-broad-except-reason

Smelt 0.26.0 removes `idioms/missing-broad-except-reason`. Delete it
from `rules` and `ignore`; until then the configuration is rejected.
`smelt config migrate` drops it from a version 2 file. Run
`smelt check --select meta/unused-suppression --fix` to delete it from inline
exceptions, and delete its entries from the debt file.

Enable Ruff's [`BLE001`](https://docs.astral.sh/ruff/rules/blind-except/)
instead. It accepts a handler that raises again or logs the traceback, not one
that only has a comment. Catch the exceptions the code can handle, or log with
`logger.exception`.

## Use full rule names

The catalog now has 114 built-in rules. Use the same qualified name in YAML,
`--select`, `--ignore`, `explain` and source comments. For example, replace
`VIS009` with `visibility/prefer-private-symbol` after reviewing the expanded
scope. A family can cap active checks in YAML. Inline exceptions require one
full name and a reason. The [mapping](https://github.com/mathisarends/smelt/blob/main/docs/proposals/rule-catalog.md) lists all 122
previous names and the five groups that now share a severity.

JSON reports use schema version 3. Read `rule` on findings and `name` on
catalog entries. The old `code` field is gone. Debt format 3 identifies rules by
name. Old baselines cannot be relabeled safely because a merged rule may report
new findings. Keep a copy of the old baseline, compare findings without debt,
and review each outstanding exception before recording a new baseline with
`smelt debt`.

## Inline call arguments

Remove `call_argument_kinds` from `style` and from package overrides. If it
was the only setting enabling [inline argument review](rules/complexity/inline-call-argument.md), add
`complexity/inline-call-argument: hint` to `rules` in the same scope. Keep
any existing rule severity or explicit disable. Review all three expression
forms together, including those a previous filter excluded. Check evaluation
order before introducing a local variable.

## 0.23.0 to 0.24.0

1. Update your [hook and CI pins](integrations.md) to 0.24.0 and refresh the
   bundled agent reference with `smelt skill install --force`. If you pin the
   editor schema, update its [URL](configuration.md#a-small-python-project)
   to `v0.24.0` for completion of the new rule names.
2. If you extend this repository's [house policy](https://github.com/mathisarends/smelt/blob/main/policies/README.md),
   update its Git tag to `v0.24.0` together with the CLI. Smelt 0.23.0 rejects
   the new rule names. Run `uv lock` and `uv run smelt check --fail-on warning`
   to review the full project. The policy enables IDM010 as an error and
   TYP011 and IDM011 as warnings. It also raises TYP009 from hint to warning.
   FWK006 stays off unless you enable it.
3. If you already enable [TYP009](rules/modeling/anonymous-dict-return.md), including through
   `style.anonymous_dict_min_keys`, check for new findings at local dictionary
   assignments. Smelt can trace `return user` back to the dictionary even
   if a call such as `save_user(user)` intervenes. It now skips `to_json`,
   so previous findings in that serializer disappear.
4. Preview the four new rules without editing your configuration.

   ```bash
   smelt check --select TYP011,IDM010,IDM011,FWK006 --show-hints
   ```

   See [records and keyword arguments](structure.md#records-and-keyword-arguments)
   for a configuration that limits FWK006 to input packages. Keep `TypedDict`
   where callers require a mapping. When rewriting `**` expressions, preserve
   evaluation order, key precedence and the difference between an omitted
   field and a field set to `None`.

## 0.22.1 to 0.23.0

1. Update your [hook and CI pins](integrations.md) to 0.23.0 and refresh the
   bundled agent reference with `smelt skill install --force`.
2. Optionally move the rules and conventions you repeat in every repository
   into one [installed policy package](configuration.md#policy-from-an-installed-package).
   Create a package that holds a `base.yml`, install it beside `smelt-cli` in
   the dependency group, hook and CI, and replace the copied entries with:

   ```yaml
   extends: [pkg:house_policy/base.yml]
   ```

   Keep project-specific architecture and deviations in the project's file.
   `smelt config show --sources` lists the files a project loads. An existing
   `extends: ../smelt.base.yml` needs no change.
3. A declared policy now enables the rule that checks it. If 0.22 reported the
   configuration warning `... is not enabled; add "<rule>: <severity>" under
   rules`, that rule now runs at its catalog severity instead:

   ```yaml
   tests:
     layout: mirror      # 0.22: warning about tests/misplaced-test
                         # 0.23: tests/misplaced-test reports errors
   ```

   Run `smelt check` once after upgrading. For each rule that starts to report,
   fix the findings, record them with `smelt debt`, or keep the policy
   unchecked as before:

   ```yaml
   rules:
     tests/misplaced-test: off
   ```

   A configuration without that warning behaves as before. Entries that only
   repeat a declared policy at the catalog severity, such as
   `architecture/layer-boundary: error` beside `architecture.layers`, are no
   longer needed; keep them when you want the list in one place.
   `smelt rules` shows which rules the configuration enables.
4. Optionally replace a committed `.smelt.schema.json` with the published
   schema. Change the modeline and delete the file:

   ```yaml
   # yaml-language-server: $schema=https://raw.githubusercontent.com/mathisarends/smelt/v0.23.0/smelt.schema.json
   ```

   Keep the local file if your editor works offline; `smelt init --schema-file`
   still writes it.

## 0.22.0 to 0.22.1

1. Update your [hook and CI pins](integrations.md) to 0.22.1 and refresh the
   bundled agent reference with `smelt skill install --force`.
2. You can run Smelt on Python 3.15. CI exercises the full suite and checks
   distribution installs on Linux, Windows and macOS.

## 0.21.0 to 0.22.0

1. Update your [hook and CI pins](integrations.md) to 0.22.0 and refresh the
   bundled agent reference with `smelt skill install --force`. Existing policies,
   debt files and report integrations can be used as-is.
2. Preview the new test-quality hints with `smelt check --select TST017` and
   `smelt check --select TST018`. [TST017](rules/tests/parameter-dependent-branch.md) reviews outcome checks
   guarded by a branch on a parameter. [TST018](rules/tests/inline-cleanup.md) reviews test
   bodies that clean up in a `finally` block. To keep both enabled, add them to
   your existing `rules` map:

   ```yaml
   rules:
     tests/parameter-dependent-branch: hint
     tests/inline-cleanup: hint
   ```

3. Optionally enable [TYP010](rules/typing/literal-duplicates-enum.md) to review `Literal` types that
   repeat a `StrEnum`'s values, or [FWK005](rules/pydantic/forbidden-settings-default.md) to warn about
   Pydantic settings defaults. With FWK005, provide values in each environment
   before removing defaults from settings classes.

## 0.20.0 to 0.21.0

1. Update your [hook and CI pins](integrations.md) to 0.21.0 and refresh the
   bundled agent reference with `smelt skill install --force`.
2. If your policy names [MOD002](rules/modeling/forbidden-class-affix.md), preview the YAML changes with
   `smelt config migrate` and apply them with `smelt config migrate --write`.
   Replace `modeling/forbidden-base-class-affix` with
   `modeling/forbidden-class-affix` in inline suppressions, CLI selectors and
   scripts that match rule names. Preview inline repairs with
   `smelt check --select MET001 --diff`. Existing `MOD002` codes and debt
   entries still work. The default checks `Base`. Set
   `style.forbidden_class_affixes` to supply a replacement list, including
   `Base` if it should still be checked.
3. If you enable [TST007](rules/tests/vacuous-assertion.md), review new findings for tests whose
   outcome checks can all be skipped by a result-dependent `if` or `match`.
   Assert the expected condition directly or check the outcome on every branch.
4. Enable the [new rules](../CHANGELOG.md#0210---2026-11-28) individually if
   they fit your policy. Project plugins can also use
   [reference matchers and module exclusions](https://github.com/mathisarends/smelt/blob/v0.25.0/docs/project-rules.md#match-references-and-exclude-modules).

## 0.19.0 to 0.20.0

1. Update your [hook and CI pins](integrations.md) to 0.20.0 and refresh the
   bundled agent reference with `smelt skill install --force`.
2. Selecting a single rule now produces a [grouped text report](cli.md#adopting-one-rule).
   If a script parses the previous finding-by-finding output, add `--verbose`
   or use `--format concise` or `--format json`.
3. If you use [LAY004](rules/layout/definition-order.md), review new ordering findings around
   methods decorated with `abstractmethod`, `cached_property`, `final` or
   `override`.

## 0.18.0 to 0.19.0

1. Update your [hook and CI pins](integrations.md) to 0.19.0 and refresh the
   bundled agent reference with `smelt skill install --force`.
2. If you use [IDM002](rules/idioms/prefer-match-type-dispatch.md), review new findings for adjacent
   `isinstance` guards that end in `return` or `raise`. The JSON field
   `expected.form` distinguishes `guard` from `elif` findings.
3. To add [project rules](https://github.com/mathisarends/smelt/blob/v0.25.0/docs/project-rules.md), list trusted local Python modules
   under `plugins` and enable their rules by name. Smelt runs these modules
   when it loads the policy, including in commit hooks and CI.

## 0.17.0 to 0.18.0

1. Update your [hook and CI pins](integrations.md) to 0.18.0 and refresh the
   bundled agent reference with `smelt skill install --force`.
2. If you already run [TST011](rules/tests/nondeterministic-data.md), review new findings for
   wall-clock reads in tests. Projects running IDM006 may
   need to explain broad exception handlers where a linter directive was the
   only preceding comment.
3. Existing policies, debt files and report integrations can be used as-is.
   Set `SMELT_NATIVE_CHECK=0` to run a check through the Python CLI when
   comparing its output with the new native path.

## 0.16.1 to 0.17.0

1. Update your [hook and CI pins](integrations.md) to 0.17.0 and refresh the
   bundled agent reference with `smelt skill install --force`.
2. Smelt no longer writes `.smelt_cache/`. Delete an existing directory and its
   ignore entry when convenient. `--no-cache` and `SMELT_DAEMON` are still
   accepted and have no effect, so scripts that pass them keep working.
3. A hook or install that builds from a Git checkout or source distribution
   needs Rust 1.98+ and a platform linker. Release wheels need neither.
4. Policies, debt files and report integrations can be used as-is.

## 0.16 to 0.16.1

1. Update your [hook and CI pins](integrations.md) to 0.16.1 and refresh the
   bundled agent reference with `smelt skill install --force`.
2. The first check with the new version populates its cache. Full, staged and
   changed checks can then share unchanged source facts. Existing policy and
   report integrations can be used as-is.

## 0.15 to 0.16

1. Update your [hook and CI pins](integrations.md) to 0.16.0 and refresh the
   bundled agent reference with `smelt skill install --force`.
2. Review the additional edits before running `smelt check --fix`. Use
   `smelt check --diff` to preview safe edits and add `--unsafe-fixes` to
   include edits that can change behavior. For example, splitting instance
   assignments ([IDM001](rules/idioms/bundled-instance-assignment.md)) can write an attribute before a
   later value raises an exception.
3. Use `smelt check --diff --suggestions` to preview fixes with the existing
   `display` applicability. Text and concise reports now label these fixes
   `[suggestion]` and count them in the summary.

## 0.14 to 0.15

1. Update your [hook and CI pins](integrations.md) to 0.15.0 and refresh the
   bundled agent reference with `smelt skill install --force`. Existing
   `version: 2` configurations remain valid.
2. Run `smelt check --fail-on warning`. If an ARC007 or IMP001 suppression on
   a facade import becomes unused after the upgrade, review the import and
   remove the obsolete suppression.
3. To get [IMP004](rules/api/prefer-facade-import.md) suggestions for third-party imports, list
   the packages in `style.third_party_reexports` and enable
   `imports/prefer-package-import`. Run Smelt in the environment that has
   those dependencies installed, including when invoking it from a hook.
4. If a script reads the JSON report from `smelt check --fix`, replace accesses
   to `fixes.ordering` and `fixes.none_defaults` with the shared `fixes.applied`
   count, `fixes.files` list and `fixes.skipped` entries. Each skipped entry
   has `path`, `code`, `line` and `reason`. Use the finding's `fix_reason`
   for LAY004 sections that Smelt cannot safely rewrite.

## 0.13 to 0.14

Upgrade the config and existing suppressions together:

1. Run `smelt config migrate` with Smelt 0.14. If a rule lacks its required
   policy, configure it where the rule should run or remove the entry if it was
   intentionally inactive. Review the diff and apply it with
   `smelt config migrate --write`. The command upgrades to `version: 2` and
   converts the workspace root, its `extends` bases and every member together.
2. Replace old `SMT?` identifiers in inline `# smelt: ignore[?]` comments by
   hand. For example, replace `SMT420` with `tests/private-access` or `TST002`,
   and keep the comment's reason. Use the [code table below](#use-the-family-rule-codes).
3. Update the [hook and CI pins](integrations.md) and run the full check with
   `smelt check --fail-on warning`.

### Use the family rule codes

Rule codes now start with their family, so a code tells you what kind of
finding it is: `ARC` architecture, `IMP` imports, `LAY` layout, `VIS`
visibility, `MOD` modeling, `TYP` typing, `CPX` complexity, `IDM` idioms, `FWK`
frameworks, `TST` tests and `MET` meta. Findings, JSON, SARIF and the rule pages
use the new codes, so update scripts or dashboards that match on `SMTnnn`.

Old codes are no longer accepted. Smelt rejects them in `rules`, `ignore`,
`--select`, `--ignore` and `smelt explain`, and each error names the new code.
`smelt config migrate` replaces old codes in `rules` with rule names and in
`ignore` with the new codes; rewrite old prefixes such as `SMT3` by hand, for
example with a family name. Inline suppressions with old codes no longer
suppress anything; `meta/unused-suppression`, on by default, reports each one
with its new code. Prefer rule names in suppressions; they do not change. Existing debt baselines keep matching without regeneration.

<details>
<summary>Old and new codes</summary>

| New | Old |
| --- | --- |
| ARC001 | SMT101 |
| ARC002 | SMT102 |
| ARC003 | SMT103 |
| ARC004 | SMT104 |
| ARC005 | SMT105 |
| ARC006 | SMT106 |
| ARC007 | SMT107 |
| ARC008 | SMT109 |
| ARC009 | SMT111 |
| ARC010 | SMT112 |
| ARC011 | SMT301 |
| ARC012 | SMT305 |
| ARC013 | SMT306 |
| ARC014 | SMT307 |
| CPX001 | SMT322 |
| CPX002 | SMT340 |
| CPX003 | SMT345 |
| CPX004 | SMT352 |
| CPX005 | SMT359 |
| CPX006 | SMT363 |
| CPX007 | SMT364 |
| FWK001 | SMT327 |
| FWK002 | SMT328 |
| IDM001 | SMT314 |
| IDM002 | SMT315 |
| IDM003 | SMT333 |
| IDM004 | SMT344 |
| IDM005 | SMT348 |
| IDM006 | SMT350 |
| IDM007 | SMT356 |
| IDM008 | SMT362 |
| IMP001 | SMT108 |
| IMP002 | SMT110 |
| IMP003 | SMT308 |
| IMP004 | SMT319 |
| LAY001 | SMT302 |
| LAY002 | SMT309 |
| LAY003 | SMT312 |
| LAY004 | SMT313 |
| LAY005 | SMT317 |
| LAY006 | SMT329 |
| LAY007 | SMT331 |
| LAY008 | SMT334 |
| LAY009 | SMT336 |
| LAY010 | SMT368 |
| LAY011 | SMT370 |
| MET001 | SMT901 |
| MET002 | SMT902 |
| MET003 | SMT903 |
| MET004 | SMT904 |
| MOD001 | SMT318 |
| MOD002 | SMT323 |
| MOD003 | SMT324 |
| MOD004 | SMT341 |
| MOD005 | SMT349 |
| MOD006 | SMT351 |
| MOD007 | SMT353 |
| MOD008 | SMT354 |
| MOD009 | SMT355 |
| MOD010 | SMT357 |
| MOD011 | SMT360 |
| MOD012 | SMT361 |
| TST001 | SMT401 |
| TST002 | SMT420 |
| TST003 | SMT421 |
| TST004 | SMT422 |
| TST005 | SMT423 |
| TST006 | SMT424 |
| TST007 | SMT425 |
| TST008 | SMT426 |
| TST009 | SMT427 |
| TST010 | SMT428 |
| TST011 | SMT431 |
| TYP001 | SMT310 |
| TYP002 | SMT311 |
| TYP003 | SMT321 |
| TYP004 | SMT337 |
| TYP005 | SMT338 |
| TYP006 | SMT346 |
| TYP007 | SMT347 |
| TYP008 | SMT371 |
| VIS001 | SMT316 |
| VIS002 | SMT320 |
| VIS003 | SMT330 |
| VIS004 | SMT335 |
| VIS005 | SMT339 |
| VIS006 | SMT343 |
| VIS007 | SMT367 |
| VIS008 | SMT369 |
| VIS009 | SMT429 |
| VIS010 | SMT430 |

</details>

### Enable the rules your policies used to enable

Version 0.23.0 [enables the rule of a declared policy](#0221-to-0230) again;
this step applies to 0.14 through 0.22. A declared policy no longer enables its
rule. Name every rule you want checked under `rules`:

```yaml
# before: layers and the mirror layout enabled their rules implicitly
architecture:
  layers:
    domain: {modules: [app.domain]}
tests:
  layout: mirror

# after
architecture:
  layers:
    domain: {modules: [app.domain]}
tests:
  layout: mirror
rules:
  architecture/layer-boundary: error
  tests/misplaced-test: error
```

The migration adds an entry at the catalog severity for each declared policy.
An option set only in a style override, such as `dataclass_options`,
is enabled in that override's `rules`, so its built-in default does not start
checking other packages. Until you migrate, each unnamed policy is a
configuration warning that fails `--fail-on warning`. Set the rule to `off` to
keep a policy unchecked. Enabling a rule whose required policy is missing is now
a configuration error instead of a silent no-op.

### Move limits into their rule entries

Rules that count something take their limit as `max` in their `rules` entry.
The `style` and `tests` limit options were removed:

| Removed option | Rule entry |
| --- | --- |
| `style.max_module_imports` | `imports/excess-module-imports: {severity: hint, max: N}` |
| `style.max_positional_parameters` | `complexity/excess-positional-parameters: {severity: warning, max: N}` |
| `style.max_comprehension_loops` | `complexity/excess-comprehension-loops: {severity: hint, max: N}` |
| `style.max_constructor_decisions` | `complexity/excess-constructor-decisions: {severity: hint, max: N}` |
| `style.max_private_definitions` | `visibility/excess-private-definitions: {severity: hint, max: N}` |
| `tests.max_patches_per_test` | `tests/excess-patches: {severity: error, max: N}` |

```yaml
# before
version: 1
style:
  max_positional_parameters: 3
  overrides:
    api:
      match: app.api
      max_positional_parameters: 2

# after
version: 2
rules:
  complexity/excess-positional-parameters: {severity: warning, max: 3}
style:
  overrides:
    api:
      match: app.api
      rules:
        complexity/excess-positional-parameters: {max: 2}
```

The migration keeps an existing severity and moves an option's reason into
the entry. An override or member entry that sets only `max` inherits the
enclosing severity. The patch limit stays project-wide: it is only valid in
the root `rules`.

### Replace project.coverage with the guard rule

`project.coverage` was removed. Enable the guard in the root config instead:

```yaml
# before
project:
  coverage: strict

# after
rules:
  architecture/uncovered-source: error
```

`--strict-coverage` still enables it for one run. The guard always reports
errors and cannot be enabled in a workspace member.

### Move layer assignments into layers

Smelt 0.14 removes `architecture.modules`. Run `smelt config migrate` to
preview the assignments grouped by layer, then apply the migration with
`--write`.

```yaml
# before
architecture:
  modules: {app.api: adapters, app.core: domain}

# after
architecture:
  layers:
    adapters:
      modules: [app.api]
    domain:
      modules: [app.core]
```

The migration retains existing layer settings, including `path` for packages
inside features. It preserves assignments from the selected `extends` chain
and migrates workspace member architectures in their own files. Resolve
conflicting layer assignments before writing the migration. If several projects
share a base, review each project's effective layer lists after migrating it.

## 0.12 to 0.13

Preview the mechanical changes with `smelt config migrate`. Review the diff,
then use `smelt config migrate --write` to apply it. Use `--config PATH` to
choose the declaring YAML file. Comments and rule severities carry forward.
Conflicts require manual review before writing. Review workspace ownership and
migrate inherited files separately.

0.13.0 changes configuration keys, rule names and uv workspace policy ownership.
YAML version 1, check report schema 2 and CLI exit codes carry forward. Existing
debt keeps its identity for rules that retain their SMT code.

### Upgrade checklist

1. **Migrate configuration.** Use the [key mapping](#split-style-from-package-architecture)
   in the root, every local `extends` base and each member file. Move
   project-wide conventions to `style`. Keep package-specific conventions
   and source rule settings under `style.overrides`. Move required/public modules
   and facade thresholds to `architecture.packages`.
2. **Review workspace ownership.** Keep `project.workspace: uv`, shared
   style and rules, graph options, canonical exports and `architecture.members`
   in the root. Move each member's feature, layer, package API and style
   override entries to that member's file. A member's `match` must start with
   one of its own top-level package names. Split a pattern such as `*.domain`
   into one entry per matching package, for example `api.domain` in the member
   that owns `api`. Copy any root layout that previously covered member
   packages into the members that still need it. A root project may continue to
   declare a layout for its own packages. Review cross-member allowances
   independently of local layers.
3. **Update rule selectors.** Use canonical `family/finding` names or stable
   SMT codes in root/member rules, style overrides, CI and hooks. Replace broad
   enabling selectors with individual entries. Use the
   [renames](#renamed-rules) and [merged codes](#merged-rules) below.
4. **Review activation and exceptions.** Source conventions tied to a rule now
   enable it where the option applies. Review the new findings from values such
   as `private_attribute_boundary`, `call_argument_kinds`, `str_enum_values`
   and the `max_*` limits. Explicit SMT345 and SMT110 use limits of 5 and 20
   where the project sets none. Give each member exception its justification
   with `{severity: ..., reason: ...}` or `{value: ..., reason: ...}`. Move any
   legacy `reasons` entries beside their corresponding values. Equally specific
   style overrides for the same package must agree on values they both set.
5. **Migrate suppressions and debt.** Update inline comments to the surviving
   SMT codes. For merged-code debt, run `smelt debt --prune`, review the
   findings under the surviving rules, then record the debt you intend to
   keep. Member debt files may take precedence over workspace root debt.
6. **Update report consumers.** JSON check findings and `smelt rules --format json`
   use canonical families and rule names. Merged checks may provide an
   `expected.kind`. `smelt config show --sources` exposes member settings under
   `workspace_members` alongside `config`. `smelt context TARGET --format json`
   includes `style` and `rule_details` for resolved values and reasons.
   Scripts parsing `--format concise` should account for the rule name between
   the SMT code and the message. Explicit `--statistics` includes hints even
   without `--show-hints`.
7. **Refresh tools and verify.** Update dependency, hook and CI pins together
   after migrating the policy.

   ```bash
   uv tool install --upgrade 'smelt-cli==0.13.0'
   smelt --version
   ```

   Use `additional_dependencies: [smelt-cli==0.13.0]` for isolated Python hooks,
   `rev: v0.13.0` for source hooks and `uvx --from smelt-cli==0.13.0 smelt check`
   in CI. Run `prek install` after updating hooks. Regenerate the editor schema
   with `smelt config schema > .smelt.schema.json` and refresh the installed skill
   with `smelt skill install --force`. Inspect a source or planned path with
   `smelt context`. Run a full `smelt check --fail-on warning` and review changes
   in behavior before using changed or staged comparisons.

A config error for a retired selector names its replacement, for example
`private-symbol-import` becomes `visibility/foreign-private-access` and
`SMT366` becomes SMT340 `complexity/inline-call-argument`.

### Split style from package architecture

Move project-wide conventions from `structure` to `style`. Split each old
`structure.contracts` entry according to which fields it sets. Keep the same
`match` in both new entries when one old contract supplied both kinds of policy.

```yaml
# 0.13 replacement for one mixed contract named "orders"
style:
  max_positional_parameters: 3
  overrides:
    orders:
      match: app.orders
      max_positional_parameters: 5
      rules: {visibility/internal-public-member: warning}
architecture:
  import_graph: {type_checking: include, transitive: true}
  packages:
    orders:
      match: app.orders
      public: ['.']
      required: [domain]
      min_imports_to_bundle: 3
      min_importers_to_export: 2
```

| Before | Use in 0.13 |
| --- | --- |
| `structure` project conventions | `style` |
| `structure.contracts.<name>` style options, rule settings and reasons | `style.overrides.<name>` |
| `structure.contracts.<name>` public, required and facade policy | `architecture.packages.<name>` |
| `structure.canonical_exports` | `architecture.canonical_exports` |
| `architecture.imports` | `architecture.import_graph` |
| `structure.imports` | `style.imports` |
| `bundle_imports_at` | `min_imports_to_bundle` |
| `export_at` | `min_importers_to_export` |
| `module_import_exempt` | `module_import_exemptions` |
| `tests.unmirrored` | `tests.mirror_exclude` |
| `tests.forbid_mocks_in` | `tests.forbidden_mock_paths` |

Threshold values migrate verbatim. A `max_*` option permits up to that number
and a `min_*` threshold starts reporting at that number. The facade bundle
threshold counts distinct import paths inside a package. The export threshold
counts external importing modules that use a symbol. `exclude` names paths
outside the selected check, and exemptions describe an exception within a rule.
Architecture uses `allow` and `deny` for access. Style uses `forbid` for syntax
conventions.

### Explicit rule activation

Replace the former `information-hiding` selector with its five rules at the
former severity:

```yaml
rules:
  visibility/internal-public-member: warning          # SMT316
  visibility/internal-public-module-symbol: warning   # SMT320
  visibility/internal-public-attribute: warning       # SMT335
  visibility/test-only-public-function: warning       # SMT429
  visibility/test-only-public-attribute: warning      # SMT430
```

These five codes also form the equivalent comma-separated CLI selection. The `visibility` family covers
additional rules. Use named entries from `smelt init --maintainability` or a
local `extends` file to replace the unreleased `smelt:recommended` preset.
Families and `ALL` in YAML can disable or cap active rules. Named `on` uses
the catalog severity.

### Renamed rules

The following reviews use more precise names. Their SMT codes still identify the
same checks and debt entries.

| Code | Previous name | Canonical name |
| --- | --- | --- |
| SMT108 | `package-import-fanout` | `imports/excess-package-imports` |
| SMT322 | `deep-object-navigation` | `complexity/excess-attribute-depth` |
| SMT349 | `stateful-dataclass` | `modeling/dataclass-field-mutation` |
| SMT359 | `nested-conditional-expression` | `complexity/forbidden-nested-conditional` |
| SMT363 | `complex-comprehension` | `complexity/excess-comprehension-loops` |
| SMT364 | `constructor-logic` | `complexity/excess-constructor-decisions` |

0.13 renames every rule to `family/finding` and merges seven pairs of rules. YAML
version 1, report schema 2, exit codes, the default rule set and every unmerged
SMT code stay the same. See the
[full rule-name mapping](../CHANGELOG.md#renamed-rules) in the changelog.

### Merged rules

| Retired | Use instead | Notes |
| --- | --- | --- |
| SMT325 | SMT309 `layout/module-docstring-convention` | `module_docstrings: require` and `forbid` both enable it. |
| SMT326 | SMT323 `modeling/forbidden-base-class-affix` | It reports both prefix and suffix. |
| SMT332 | SMT331 `layout/file-name-convention` | There is one finding per file. |
| SMT342 | SMT341 `modeling/str-enum-value-convention` | Set `style.str_enum_values: auto` if you used SMT341 for auto values. The default `explicit` matches the former SMT342. |
| SMT358 | SMT357 `modeling/implicit-duration-unit` | It also reports unitless duration names. |
| SMT365 | SMT339 `visibility/foreign-private-access` | It also reports private module symbols. |
| SMT366 | SMT340 `complexity/inline-call-argument` | Set `style.call_argument_kinds` to keep the former scope: `[await]` for SMT340 alone, `[comprehension, aggregate]` for SMT366 alone. |

The SMT326, SMT357/358 and SMT339/365 merges can report more findings when the
old config enabled only one half. Review them or narrow the scope wherever
the surviving rule offers an option.

## 0.11.1 to 0.12.0

0.12.0 retains report schema 2, YAML version 1, grouped debt baseline version 2,
the default rule set and exit codes. No baseline rewrite is required. The two
new reviews require explicit selection. See the
[changelog](../CHANGELOG.md#0120---2026-11-16).

### Upgrade checklist

1. Update installation, dependency, hook and CI pins together:

   ```bash
   uv tool install --upgrade 'smelt-cli==0.12.0'
   # or: python -m pip install --upgrade 'smelt-cli==0.12.0'
   smelt --version
   ```

   Use `additional_dependencies: [smelt-cli==0.12.0]` for isolated Python hooks,
   `rev: v0.12.0` for source hooks and `uvx --from smelt-cli==0.12.0 smelt check`
   in CI. Run `prek install` after updating hooks.

2. Refresh the editor schema with `smelt config schema > .smelt.schema.json`
   and the agent skill with `smelt skill install --force`. Preserve local skill
   edits first and retain `--destination` for a custom installation. Run
   `smelt check --show-hints --fail-on warning`, plus the project's tests and
   other checks, before relying on changed/staged comparisons.

3. Adopt the new reviews deliberately:

   | Rule | Activation | Review |
   | --- | --- | --- |
   | [SMT366](https://github.com/mathisarends/smelt/blob/v0.12.0/docs/rules/SMT366.md) | `rules: {comprehension-in-call-argument: hint}` | List, set and dict comprehensions passed directly to calls |
   | [SMT367](rules/complexity/excess-private-definitions.md) | `rules: {excess-private-definitions: hint}` | Modules above `structure.max_private_definitions` (default 12) |

   Repairs remain manual. SMT366 skips generator expressions and conditional
   or repeated expression contexts; preserve callable lookup and argument
   evaluation order when naming intermediate collections. SMT367 counts private
   top-level classes, functions and PEP 695 aliases, lists constants separately
   and does not infer cohesion or safe extraction. Closest-package limits,
   including zero, are supported; setting a threshold alone does not enable it.

## 0.11.0 to 0.11.1

0.11.1 retains report schema 2, YAML version 1, grouped debt baseline version 2,
the default rule set and exit codes. No baseline rewrite is required. Existing
package policies now also check discovered tests and `conftest.py`, including
configured test roots inside source packages. See the
[changelog](../CHANGELOG.md#0111---2026-11-16).

### Upgrade checklist

1. Update installation, dependency, hook and CI pins together:

   ```bash
   uv tool install --upgrade 'smelt-cli==0.11.1'
   # or: python -m pip install --upgrade 'smelt-cli==0.11.1'
   smelt --version
   ```

   Use `additional_dependencies: [smelt-cli==0.11.1]` for isolated Python hooks,
   `rev: v0.11.1` for source hooks and `uvx --from smelt-cli==0.11.1 smelt check`
   in CI. Run `prek install` after updating hooks.

2. Refresh the editor schema with `smelt config schema > .smelt.schema.json`
   and the agent skill with `smelt skill install --force`. Preserve local skill
   edits first and retain `--destination` for a custom installation.

3. Run `smelt check --show-hints --fail-on warning`, plus the project's tests
   and other checks. Review previously missed test imports for public entry
   points (SMT107), configured bundling thresholds (SMT108), and existing package
   re-exports when SMT319 is enabled. Repair imports according to the existing
   package policy. No new setting or automatic rewrite is introduced; SMT109's
   `count_tests` opt-in remains unchanged.

## 0.10.0 to 0.11.0

0.11.0 retains report schema 2, YAML version 1, grouped debt baseline version 2,
the default rule set and exit codes. No baseline rewrite is required. The four
new rules require explicit selection or package policy. See the
[changelog](../CHANGELOG.md#0110---2026-11-16).

### Upgrade checklist

1. Update installation, dependency, hook and CI pins together:

   ```bash
   uv tool install --upgrade 'smelt-cli==0.11.0'
   # or: python -m pip install --upgrade 'smelt-cli==0.11.0'
   smelt --version
   ```

   Use `additional_dependencies: [smelt-cli==0.11.0]` for isolated Python hooks,
   `rev: v0.11.0` for source hooks and `uvx --from smelt-cli==0.11.0 smelt check`
   in CI. Run `prek install` after updating hooks.

2. Refresh the editor schema with `smelt config schema > .smelt.schema.json`
   and the agent skill with `smelt skill install --force`. Preserve local skill
   edits first and retain `--destination` for a custom installation. Run
   `smelt check --show-hints --fail-on warning`, plus the project's tests and
   other checks, before relying on changed/staged comparisons.

3. Adopt the new reviews deliberately:

   | Rule | Activation | Review |
   | --- | --- | --- |
   | [SMT110](rules/complexity/excess-module-imports.md) | `structure.max_module_imports: 10` | Distinct direct imports across project packages; choose a threshold for your project |
   | [SMT363](rules/complexity/excess-comprehension-steps.md) | `rules: {complex-comprehension: hint}` | Excessive iteration clauses, conditional elements and compound filters |
   | [SMT364](rules/complexity/excess-constructor-decisions.md) | `rules: {constructor-logic: hint}` | Constructor decisions above `structure.max_constructor_decisions` (default 2) |
   | [SMT365](https://github.com/mathisarends/smelt/blob/v0.11.0/docs/rules/SMT365.md) | `rules: {cross-module-private-attribute: warning}` | Private member accesses through known project receivers owned by another module |

   Repairs remain manual. SMT110 exempts package initializers and declared
   composition roots by default; `module_import_exempt: []` includes them.
   SMT363 supports `structure.max_comprehension_loops`; preserve generator
   laziness when rewriting. SMT364 excludes nested helper bodies and supports
   a zero decision limit. SMT365 skips unknown receiver types and ambiguous
   inheritance; `structure.private_attribute_boundary: package` permits
   cooperation within the immediate package. Closest-package overrides apply.

## 0.9.0 to 0.10.0

0.10.0 retains report schema 2, YAML version 1, grouped debt baseline version 2,
the default rule set and exit codes. No baseline rewrite is required. The two
new rules require explicit selection. See the
[changelog](../CHANGELOG.md#0100---2026-11-16).

### Upgrade checklist

1. Update installation, dependency, hook and CI pins together:

   ```bash
   uv tool install --upgrade 'smelt-cli==0.10.0'
   # or: python -m pip install --upgrade 'smelt-cli==0.10.0'
   smelt --version
   ```

   Use `additional_dependencies: [smelt-cli==0.10.0]` for isolated Python hooks,
   `rev: v0.10.0` for source hooks and `uvx --from smelt-cli==0.10.0 smelt check`
   in CI. Run `prek install` after updating hooks.

2. Refresh the editor schema with `smelt config schema > .smelt.schema.json`
   and the agent skill with `smelt skill install --force`. Preserve local skill
   edits first and retain `--destination` for a custom installation. Run
   `smelt check --show-hints --fail-on warning`, plus the project's tests and
   other checks, before relying on changed/staged comparisons.

3. Adopt the new reviews deliberately:

   | Rule | Activation | Review |
   | --- | --- | --- |
   | [SMT361](rules/modeling/parallel-record-fields.md) | `rules: {parallel-record-fields: hint}` | Declared sequence fields of one instance paired with `zip` |
   | [SMT362](rules/idioms/loop-invariant-collection.md) | `rules: {loop-invariant-collection: hint}` | Repeated membership-set comprehensions over proven immutable inputs in passive `for` loops |

   Repairs remain manual. Review whether parallel fields represent records or
   deliberate column storage before restructuring them. Preserve guards, empty
   loops and evaluation order when moving lookup collections. SMT362 initially
   recognizes tuple literals and explicit immutable tuple/frozen-record inputs
   using local standard-library dataclasses and plain field types; Pydantic
   snapshots and `Annotated` fields remain outside its inference limits.

## 0.8.0 to 0.9.0

0.9.0 retains report schema 2, YAML version 1, grouped debt baseline version 2,
the default rule set and exit codes. No baseline rewrite is required. The thirteen
new rules require explicit selection or package policy. See the
[changelog](../CHANGELOG.md#090---2026-11-16).

### Upgrade checklist

1. Update installation, dependency, hook and CI pins together:

   ```bash
   uv tool install --upgrade 'smelt-cli==0.9.0'
   # or: python -m pip install --upgrade 'smelt-cli==0.9.0'
   smelt --version
   ```

   Use `additional_dependencies: [smelt-cli==0.9.0]` for isolated Python hooks,
   `rev: v0.9.0` for source hooks and `uvx --from smelt-cli==0.9.0 smelt check`
   in CI. Run `prek install` after updating hooks.

2. Refresh the editor schema with `smelt config schema > .smelt.schema.json`
   and the agent skill with `smelt skill install --force`. Preserve local skill
   edits first and retain `--destination` for a custom installation. Run
   `smelt check --show-hints --fail-on warning`, plus the project's tests and
   other checks, before relying on changed/staged comparisons.

3. Adopt the new reviews deliberately:

   | Rule | Activation | Review |
   | --- | --- | --- |
   | [SMT348](rules/layout/missing-interface-docstring.md) | `rules: {missing-interface-docstring: hint}` | Abstract and Protocol method contracts without docstrings |
   | [SMT349](rules/modeling/dataclass-field-mutation.md) | `rules: {stateful-dataclass: hint}` | Dataclasses that mutate their fields after construction |
   | [SMT350](https://github.com/mathisarends/smelt/blob/v0.25.0/docs/rules/idioms/missing-broad-except-reason.md) | `rules: {missing-broad-except-reason: hint}` | Broad exception handlers without an explanatory comment |
   | [SMT351](rules/modeling/missing-dataclass-option.md) | `structure.contracts.<name>: {match: app, dataclass_options: [slots]}` | Dataclasses missing required `frozen`, `slots` or `kw_only` options |
   | [SMT352](rules/complexity/duplicate-function.md) | `rules: {duplicate-function: warning}` | Matching module-level function implementations within a root package |
   | [SMT353](rules/modeling/prefer-project-base-class.md) | `structure.contracts.<name>: {match: app, bases: {pydantic.BaseModel: app.core.Options}}` | Direct inheritance from an outside base with a project replacement |
   | [SMT354](rules/modeling/prefer-domain-exception.md) | `structure.contracts.<name>: {match: app, errors: {base: app.errors.AppError}}` | Builtin exceptions raised instead of the project hierarchy |
   | [SMT355](rules/modeling/duplicate-class-name.md) | `rules: {duplicate-class-name: warning}` | Public top-level class names repeated within a package |
   | [SMT356](rules/idioms/duplicate-narrowing-assert.md) | `rules: {duplicate-narrowing-assert: warning}` | Attribute narrowing assertions repeated across methods |
   | [SMT357](rules/modeling/implicit-duration-unit.md) | `rules: {missing-duration-unit: warning}` | Numeric duration names without a unit suffix |
   | [SMT358](https://github.com/mathisarends/smelt/blob/v0.9.0/docs/rules/SMT358.md) | `rules: {prefer-named-duration: warning}` | Literal durations in supported sleep, timeout and clock expressions |
   | [SMT359](rules/complexity/forbidden-nested-conditional.md) | `rules: {nested-conditional-expression: hint}` | Conditional expressions nested in result branches |
   | [SMT360](rules/modeling/mutable-field-in-frozen-dataclass.md) | `rules: {mutable-field-in-frozen-dataclass: warning}` | Mutable container fields on frozen dataclasses |

   Repairs remain manual. Preserve exception behavior and duration units when
   changing interfaces. Review ownership and caller aliases before replacing
   mutable containers: `Mapping` alone does not freeze a dictionary, and a
   mapping proxy needs a defensive copy to isolate it from the caller. Preserve
   lazy evaluation when expanding nested conditional expressions. Follow each
   rule's documented inference limits before treating a finding as a defect.

## 0.7.0 to 0.8.0

0.8.0 retains report schema 2, YAML version 1, grouped debt baseline version 2,
the default rule set and exit codes. No baseline rewrite is required. The five
new rules require explicit selection or package policy. See the
[changelog](../CHANGELOG.md#080---2026-11-14).

### Upgrade checklist

1. Update installation, dependency, hook and CI pins together:

   ```bash
   uv tool install --upgrade 'smelt-cli==0.8.0'
   # or: python -m pip install --upgrade 'smelt-cli==0.8.0'
   smelt --version
   ```

   Use `additional_dependencies: [smelt-cli==0.8.0]` for isolated Python hooks,
   `rev: v0.8.0` for source hooks and `uvx --from smelt-cli==0.8.0 smelt check`
   in CI. Run `prek install` after updating hooks.

2. Refresh the editor schema with `smelt config schema > .smelt.schema.json`
   and the agent skill with `smelt skill install --force`. Preserve local skill
   edits first and retain `--destination` for a custom installation. Run
   `smelt check --show-hints --fail-on warning`, plus the project's tests and
   other checks, before relying on changed/staged comparisons.

3. Adopt the new reviews deliberately:

   | Rule | Activation | Review |
   | --- | --- | --- |
   | [SMT343](rules/visibility/redundant-private-delegate.md) | `rules: {redundant-private-delegate: hint}` | Methods that only forward unchanged arguments to an exclusive private helper |
   | [SMT344](rules/idioms/redundant-name-alias.md) | `rules: {redundant-name-alias: hint}` | Module aliases that only repeat a class or function name |
   | [SMT345](rules/complexity/excess-positional-parameters.md) | `structure.contracts.<name>: {match: app, max_positional_parameters: 2}` | Parameters beyond the package limit must be keyword-only |
   | [SMT346](rules/typing/prefer-unquoted-annotations.md) | `rules: {prefer-deferred-annotations: hint}` | Quoted annotations that can use deferred evaluation |
   | [SMT347](rules/modeling/anonymous-tuple-record.md) | `rules: {anonymous-tuple-type: hint}` | Fixed tuple types with repeated element types or at least three fields |

   Repairs remain manual. Update callers when making parameters keyword-only;
   preserve callbacks with externally defined positional signatures. Before
   removing aliases or delegates, review external consumers and framework hooks.
   When adding an annotations future import, verify runtime annotation consumers.
   A repeated tuple shape does not prove that two records describe one concept.

## 0.6.0 to 0.7.0

0.7.0 retains report schema 2, YAML version 1, grouped debt baseline version 2,
the default rule set and exit codes. No baseline rewrite is required. The six
new rules are opt-in. See the [changelog](../CHANGELOG.md#070---2026-11-14).

### Upgrade checklist

1. Update installation, dependency, hook and CI pins together:

   ```bash
   uv tool install --upgrade 'smelt-cli==0.7.0'
   # or: python -m pip install --upgrade 'smelt-cli==0.7.0'
   smelt --version
   ```

   Use `additional_dependencies: [smelt-cli==0.7.0]` for isolated Python hooks,
   `rev: v0.7.0` for source hooks and `uvx --from smelt-cli==0.7.0 smelt check`
   in CI. Run `prek install` after updating hooks.

2. Refresh the editor schema with `smelt config schema > .smelt.schema.json` and
   the agent skill with `smelt skill install --force` (preserve local edits
   first). Then run `smelt check --show-hints --fail-on warning`.

3. Adopt the new reviews deliberately:

   | Rule | Activation | Review |
   | --- | --- | --- |
   | [SMT337](rules/typing/deprecated-async-contextmanager-return.md) | `rules: {deprecated-async-contextmanager-return: warning}` | `AsyncIterator` returns on `@asynccontextmanager` |
   | [SMT338](rules/typing/duplicate-literal-type.md) | `rules: {duplicate-literal-type: hint}` | Repeated multi-value `Literal` types |
   | [SMT339](rules/visibility/foreign-private-access.md) | `rules: {private-symbol-import: warning}` | Production access to private project symbols |
   | [SMT340](rules/complexity/inline-call-argument.md) | `rules: {await-in-call-argument: hint}` | Awaited results passed directly as arguments |
   | [SMT341](rules/modeling/str-enum-value-convention.md) | `rules: {str-enum-auto-values: hint}` | `StrEnum` values via `auto()` |
   | [SMT342](https://github.com/mathisarends/smelt/blob/v0.7.0/docs/rules/SMT342.md) | `rules: {str-enum-explicit-values: hint}` | `StrEnum` values as explicit strings |

   SMT341 and SMT342 enforce opposite conventions; enable at most one. All
   repairs remain manual.

4. Scripts parsing text or concise output: details are now labelled by name
   (`Suggested name: _hits`) and repair advice shared by several findings of one
   rule is listed once under "Repairs shared by several findings". Prefer
   `--format json` for automation; it is unchanged.

## 0.5.0 to 0.6.0

0.6.0 retains report schema 2, YAML version 1, grouped debt baseline version 2,
the default rule set and exit codes. No baseline rewrite is required. The six
new rules are opt-in. See the [changelog](../CHANGELOG.md#060---2026-11-08).

### Upgrade checklist

1. Update installation, dependency, hook and CI pins together:

   ```bash
   uv tool install --upgrade 'smelt-cli==0.6.0'
   # or: python -m pip install --upgrade 'smelt-cli==0.6.0'
   smelt --version
   ```

   Use `additional_dependencies: [smelt-cli==0.6.0]` for isolated Python hooks,
   `rev: v0.6.0` for source hooks and `uvx --from smelt-cli==0.6.0 smelt check`
   in CI. Run `prek install` after updating hooks. Source installs require
   Rust 1.88+ and a platform linker; wheels include the native client.

2. Refresh the editor schema with `smelt config schema > .smelt.schema.json`.
   Review `smelt config show --sources`, then run
   `smelt check --show-hints --fail-on warning` and the project's hooks and tests
   before relying on staged checks or updating accepted debt. Keep the reviewed
   configuration; `init --maintainability` is a starter, not a migration command.

3. Install the bundled agent skill with `smelt skill install`. To refresh an
   existing copy after upgrading, use `smelt skill install --force`; this replaces
   local edits and obsolete references. Preserve customizations first and use
   `--destination` for a custom skill location. See [CLI](cli.md#agent-skill).

4. Adopt the new reviews deliberately:

   | Rule | Activation | Review |
   | --- | --- | --- |
   | [SMT331](rules/layout/file-name-convention.md) | `structure.file_naming.yaml_extension: yaml` (or `yml`) | Canonical YAML extensions |
   | [SMT332](https://github.com/mathisarends/smelt/blob/v0.6.0/docs/rules/SMT332.md) | `structure.file_naming.compose_basename: compose` (or `docker-compose`) | Canonical Compose basenames |
   | [SMT333](rules/idioms/prefer-callable-instance.md) | `rules: {prefer-callable-instance: hint}` | Single public instance method |
   | [SMT334](rules/layout/misplaced-private-constant.md) | `rules: {private-class-constant: warning}` | Private literal class constants |
   | [SMT335](rules/visibility/prefer-private-symbol.md) | `rules: {internal-public-attribute: warning}` | Public data without external use |
   | [SMT336](rules/layout/redundant-module-name.md) | `rules: {redundant-module-name: hint}` | Module filenames repeating package context |

   Filename, symbol and placement repairs remain manual. Review imports,
   inheritance, framework contracts and consumers outside the analysis scope
   before renaming or moving code. Hidden YAML files and dotted Compose variants
   are included when file-naming policy is enabled; exclusions still apply.

### Information-hiding selection

Existing rule configurations keep their behavior. To adopt the complete policy,
replace the individual SMT316/SMT320/SMT335/SMT429/SMT430 entries with
`information-hiding: warning`, retaining any desired individual exceptions beside
it. If your previous selection omitted some members, adopting the group enables
them too. Public APIs used only by tests are included. Codes, inline suppressions
and debt fingerprints do not change; no baseline rewrite is required.

`smelt init --maintainability` writes this group in new configurations, which adds
SMT320 and SMT335 to its former review selection. Existing configurations are not
rewritten. Catalog/report rule metadata gains an additive `groups` list.
See [information-hiding scope and precedence](rule-selection.md#information-hiding).

## 0.4.0 to 0.5.0

0.5.0 retains report schema 2, YAML version 1, the default rule set and exit
codes. The eight new checks are opt-in. Debt baseline writes change format, and
SMT321 debt identities need review. See the
[changelog](../CHANGELOG.md#050---2026-11-02) for all release details.

### Upgrade checklist

1. Update local, hook and CI installations together before rewriting a baseline:

   ```bash
   uv tool install --upgrade 'smelt-cli==0.5.0'
   # or: python -m pip install --upgrade 'smelt-cli==0.5.0'
   smelt --version
   ```

   Use `additional_dependencies: [smelt-cli==0.5.0]` for isolated Python hooks,
   `rev: v0.5.0` for source hooks and `uvx --from smelt-cli==0.5.0 smelt check`
   in CI. Run `prek install` after updating hooks.

2. Refresh the editor schema with `smelt config schema > .smelt.schema.json`.
   Run `smelt check --show-hints --fail-on warning` and inspect stored debt with
   `smelt debt --show` before pruning or re-recording it. Review unscoped SMT321
   debt explicitly; pruning does not accept current findings.

3. Adopt new rules deliberately through `rules` or `--select`: [SMT324](rules/modeling/prefer-str-enum-discriminator.md),
   [SMT326](https://github.com/mathisarends/smelt/blob/v0.5.0/docs/rules/SMT326.md), [SMT327](rules/pydantic/prefer-secret-type.md), [SMT328](rules/dishka/redundant-provider.md),
   [SMT329](rules/layout/callee-before-caller.md), [SMT330](rules/api/misplaced-dunder-all.md) and [SMT431](rules/tests/nondeterministic-data.md).
   Activate [SMT325](https://github.com/mathisarends/smelt/blob/v0.5.0/docs/rules/SMT325.md) with a package contract's
   `module_docstrings: require`. These new checks do not rewrite code.

### Grouped debt baselines

New `smelt debt` and `smelt debt --prune` writes use grouped JSON version 2;
version-1 files remain readable, but older Smelt versions cannot read version 2.
Pruning upgrades assessed debt without accepting new findings and retains debt
for inactive rules. Report JSON schema 2 and configuration version 1 stay unchanged.

SMT321 fingerprints now distinguish enclosing functions. Existing fingerprints
without that identity require review and explicit re-recording; `--prune` removes
them without accepting current findings. This prevents an old violation in one
function from hiding a newly introduced violation in another. Use `smelt debt
--show [PATHS]` to inspect stored debt without rewriting it. See
[adoption](adoption.md#grouped-baselines-and-inspection).

### Changes in findings

With `bundle_imports_at: 2`, [SMT108](rules/api/excess-package-import-paths.md) now reviews mixed package
facade and implementation imports and includes missing export proposals. Bundling
advice is withheld when the proposed caller/facade edges close a known runtime
import cycle. Existing enabled policies can therefore produce different findings.

## 0.3.0 to 0.4.0

0.4.0 retains report schema 2, YAML version 1, the default rule set and exit
codes. SMT321, SMT322 and SMT323 are opt-in. Custom rule implementations need
the import migration below. See the
[changelog](../CHANGELOG.md#040---2026-11-01) for all release details.

### Upgrade checklist

1. Update installation, dependency, hook and CI pins together:

   ```bash
   uv tool install --upgrade 'smelt-cli==0.4.0'
   # or: python -m pip install --upgrade 'smelt-cli==0.4.0'
   smelt --version
   ```

   Use `additional_dependencies: [smelt-cli==0.4.0]` for isolated Python hooks,
   `rev: v0.4.0` for source hooks and `uvx --from smelt-cli==0.4.0 smelt check`
   in CI. Both published hooks now run on every commit, including policy-only
   changes. Keep `always_run: true` for local hooks, then run `prek install`.

2. Custom rule implementations must import and inherit `smelt.rules.base.Rule`
   instead of `BaseRule`. Annotations referring to the former structural `Rule`
   protocol must use `smelt.rules.base.RuleContract`. Stable SMT codes and
   diagnostic identities are unchanged.

3. Refresh the editor schema with `smelt config schema > .smelt.schema.json`.
   Review the effective policy with `smelt config show --sources`, then run
   `smelt check --show-hints --fail-on warning` before relying on staged checks
   or replacing accepted debt. Resolve any new SMT901 reports by using known
   SMT codes or prefixes in inline suppressions.

4. Adopt new capabilities deliberately: [shared configuration](configuration.md#shared-local-policy)
   uses `extends`; [SMT321](rules/idioms/fallback-on-falsy-value.md), [SMT322](rules/complexity/excess-attribute-depth.md) and
   [SMT323](rules/modeling/forbidden-class-affix.md) require rule selection. SMT321 rewrites require both
   `--fix` and `--unsafe-fixes`; review intentional falsy defaults first. SMT322
   and SMT323 never rename symbols or rewrite navigation.

### Configuration filenames

`smelt init` now creates `smelt.yml`. Existing `smelt.yaml` files continue to
work, and `init --force` updates an existing file in place. If both filenames
exist in one directory, `smelt.yml` takes precedence; use `--config` to select
the other file explicitly. Cached and staged checks use the same preference.

### Changes in findings and review evidence

Report schema 2 and YAML version 1 are retained. Shared-helper grouping and
cycle/helper context add metadata without replacing individual findings. The
default cycle scopes and rule activation are unchanged. Unused new configuration
options do not change existing policy hashes.

Unknown inline suppression identifiers now produce SMT901 instead of silently
doing nothing. Inline comments use SMT codes/prefixes; YAML and CLI also accept
rule names. Existing recognized suppression identities are unchanged.

Literal lazy-export tables require a matching guarded `importlib` forwarding
handler. Supported `__all__` declarations are literal names or sorted/list/tuple
of that table. Arbitrary handler code, table mutation/escape, shadowed forwarding
operations and a `.pyi` export alone do not verify a runtime API. This evidence is
shared by visibility reviews, facade export review and canonical ownership.
This identifies symbol ownership; it does not infer dynamic import execution.
Layer/cycle analysis retains its existing explicit import graph, and SMT319
retains its direct static re-export requirement. Dynamic loading remains an
analysis limit; no new routing advice or architecture exemption is introduced.
See [configuration](configuration.md) for the optional ownership and cycle keys.

## 0.2.0 to 0.3.0

0.3.0 changes the JSON check-report contract. Existing YAML configurations keep
`version: 1`; the default rule set and exit codes are unchanged. SMT109 and SMT320
require deliberate adoption. Read the [changelog](../CHANGELOG.md#030---2026-11-01)
for the complete release details.

| What changed | What to do |
| --- | --- |
| JSON check and error documents use `schema_version: 2` | Update consumers before upgrading CI; see the example below. |
| JSON coverage is compact by default | Add `--show-coverage` if a consumer needs roots, policies, Python targets, ordering barriers or the per-file inventory. |
| Visibility boundaries are shared through `usage_scopes` | Resolve each finding's `expected.usage_scope_index` against the report-level array. |
| Text groups related ordering findings and omits empty details | Use JSON for structured consumers, or `--format concise` for one line per finding. |
| Existing checks recognize more evidence | Review the findings changes below before replacing accepted debt. |
| New facade and module-symbol reviews | Adopt their settings separately if useful; neither rewrites code. |

### Upgrade checklist

1. Update JSON consumers as described below, then update every installation pin
   together: project dependency and lockfile, isolated hook dependencies, Git hook
   tags and CI commands. For a tool installation:

   ```bash
   uv tool install --upgrade 'smelt-cli==0.3.0'
   # or: python -m pip install --upgrade 'smelt-cli==0.3.0'
   smelt --version
   ```

   Use `additional_dependencies: [smelt-cli==0.3.0]` for an isolated Python hook,
   `rev: v0.3.0` for a source hook, and
   `uvx --from smelt-cli==0.3.0 smelt check` in CI. Run `prek install` after updating
   hooks. See the complete [integration examples](integrations.md).

2. Refresh the local editor schema from the configuration directory:

   ```bash
   smelt config schema > .smelt.schema.json
   smelt config show
   ```

   Keep the reviewed YAML. `init --maintainability` is a starter for new configs;
   do not use `init --force` to migrate an existing policy.

3. Run a full review before relying on staged or changed-only results:

   ```bash
   smelt check --show-hints --fail-on warning
   smelt check --format json --show-coverage > smelt-report.json
   ```

   Exit `1` means findings meet the selected threshold; exit `2` means a usage,
   configuration or analysis error. Inspect these results before recording or
   pruning debt. Existing SMT codes and debt identities remain valid.

4. Stage the intended changes, run `smelt check --staged --fail-on warning`, then
   run the project's hooks and tests. Full CI checks still enforce the whole
   adopted policy.

Python 3.12+ remains required; use an interpreter that can parse your project's
syntax. Wheels include the native client for Linux x86_64/aarch64, Windows x86_64
and macOS x86_64/aarch64. Source installs, including Git-based hooks, require
Rust 1.88+ and a platform linker. This requirement was introduced in 0.2.0.

### JSON report consumers

Before, schema 1 embedded visibility boundaries in each finding:

```python
scope = finding["expected"].get("usage_scope")
```

Schema 2 stores each distinct boundary once. A consumer that supports both
released formats can normalize it as follows:

```python
def usage_scope(report, finding):
    version = report["schema_version"]
    if version not in (1, 2):
        raise ValueError(f"Unsupported Smelt report schema: {version}")
    expected = finding.get("expected") or {}
    if version == 1:
        return expected.get("usage_scope")
    index = expected.get("usage_scope_index")
    return None if index is None else report["usage_scopes"][index]
```

The index is zero-based; `0` is valid. The array is absent when there are no
usage scopes. Error documents also use schema 2 and retain `status: error` and
`error`; handle them before iterating findings. For coverage details, change:

```bash
smelt check --format json --show-coverage
```

`--show-coverage` restores the full coverage payload; it still emits schema 2 and
does not restore embedded usage scopes. JSON retains every ordering finding even
when text groups them. SARIF remains 2.1.0 and exposes shared visibility boundaries
under `runs[].properties.usageScopes`. Scope, comparison metadata, configuration
warnings and exit thresholds remain available. See [CLI and reports](cli.md).

### Adopt the new reviews

For a project with an `app.browser` package, merge these entries into the existing
configuration, adjusting the package name:

```yaml
rules:
  internal-public-module-symbol: warning  # SMT320

structure:
  contracts:
    browser-api:
      match: app.browser
      export_at: 3                       # SMT109; minimum 2 outside importers
      count_tests: false                 # true also counts discovered tests
```

[SMT109](rules/api/missing-facade-export.md) reviews widely imported implementation names missing
from a package facade. Its default severity is `hint`, so use `--show-hints` to
see it. Review ownership and initialization before adding exports; a missing
cycle witness does not establish import safety.

[SMT320](rules/visibility/prefer-private-symbol.md) reviews public uppercase module assignments and PEP 695
type aliases without observed external use or public-signature evidence. Exports,
analyzed callers and public annotations preserve names. Excluded and external
consumers remain unassessed. Review the API before renaming. See the full
[source conventions](structure.md) for both rules and their limits.

### Changes in findings under existing policies

- SMT313 can report ordering opportunities previously blocked by builtin unions
  such as `str | bytes` on declared Python 3.10+ targets. Defaults, unknown types
  and namespace mutations retain conservative barriers. Python 3.12/3.13 forward
  references can still require `from __future__ import annotations`.
- SMT424/SMT425/SMT426 follow one directly executed, unambiguous local helper,
  including awaited async helpers. Outcome recognition can remove a hint; an
  unbounded wait hidden in a helper can add one. Async caller deadlines do not
  bound synchronous subprocesses. Further calls and imported helper bodies
  remain outside inference.
- Visibility reviews preserve members of classes exported through static facades
  and re-export chains. SMT429 distinguishes test-only function references from
  helpers also used internally. Fewer hints do not establish that code is unused.
- Multiline suppression comments now follow their logical statement. Exceptions
  on individual imported names stay local; inspect changed suppression findings.
- Overlapping test roots use the most specific root. SMT108/SMT109 thresholds
  choose the most specific matching package pattern; equally specific conflicting
  settings are configuration errors. Consolidate those settings if needed.

## 0.1.x to 0.2.0 or later

Apply the [configuration migration table](configuration.md#breaking-change-migration)
first. Removed `review_*`, assertion/private-import switches, binary helper
conventions and `ordering.enabled` become errors. Enable fixed checks by name
under `rules`; ordering options alone do not enable SMT313. Configuration stays
`version: 1`, and stable SMT codes remain aliases.

Then apply the 0.3.0 report migration above. For upgrades from before 0.1.4, also
review the [activation changes](../CHANGELOG.md#014---2026-10-29): import cycles
and unclassified-module hints require explicit selection.
