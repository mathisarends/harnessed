# Test policies

## Optional test quality policies

Test mirroring and test quality are independent.
When `project.test_roots` overlap, the most specific declared root owns each test,
independent of list order. Mirror paths are relative to that root.

Tests also obey [package API policies](structure.md#suggestions-to-bundle-implementation-imports):
api/forbidden-module-import enforces declared public entry points, api/excess-package-import-paths reviews configured import
bundling thresholds, and opt-in api/prefer-facade-import suggests existing package re-exports.
This includes `conftest.py` and configured test roots inside a source package.
`tests.quality_exclude` does not exempt these imports; a contract's
`test_access: mirrored` lets tests that mirror one of its modules import its
internals. api/missing-facade-export's `count_tests`
option remains separate: it controls whether test demand suggests adding exports.

Enable the policies that match your unit-test conventions in the existing YAML
configuration:

```yaml
tests:
  layout: mirror
  forbidden_mock_paths:
  - '**/tests/**/domain/**'
  assertion_helpers:
  - tests.assertions.assert_user
  timeout_helpers:
  - tests.timing.deadline
  quality_exclude: []
rules:
  tests/excess-patches: {severity: error, max: 2}
  tests/private-access: error
  tests/string-patch-target: error
  tests/missing-outcome-check: warning
  tests/vacuous-assertion: warning
  tests/unbounded-wait: warning
  tests/independent-case-loop: hint
  tests/missing-await-assertion: warning
  tests/parameter-dependent-branch: hint
  tests/inline-cleanup: hint
  visibility/prefer-private-symbol: warning
```

| Rule | Checks |
| --- | --- |
| tests/private-access | Private production imports, module access, known/typed instance reads (also through same-file helpers, `__new__` and one public attribute) and private names in `monkeypatch.setattr`/`patch.object` |
| tests/forbidden-mock | Recognized mocking operations in the configured test paths, including conftest fixtures |
| tests/string-patch-target | Literal string targets of patch, patch.dict, patch.multiple and MonkeyPatch setattr/delattr |
| tests/excess-patches | Recognized patch calls exceeding the per-test limit, including decorators, patch.object and MonkeyPatch attribute replacement |
| tests/missing-outcome-check | No recognized explicit outcome assertion (warning by default) |
| tests/vacuous-assertion | Every recognized outcome can be skipped or pass trivially (warning) |
| tests/unbounded-wait | Known waits without local deadlines or replacement of the asyncio scheduler clock (warning) |
| tests/independent-case-loop | Small literal loops containing candidate independent cases (hint) |
| tests/missing-await-assertion | Call-only assertions on known async mocks without corresponding await evidence (warning) |
| [tests/duplicate-test-double](rules/tests/duplicate-test-double.md) | Explicit doubles of the same project port across test modules in one workspace member (hint) |
| [tests/missing-mock-spec](rules/tests/missing-mock-spec.md) | Unspecced mocks used through collaborator attributes, also through fixtures, and `SimpleNamespace` stand-ins holding mocks passed to production code (hint) |
| [tests/stubbed-subject](rules/tests/stubbed-subject.md) | A test replaces a method or private collaborator of the production object it then exercises (warning) |
| [tests/fixture-shadowing](rules/tests/fixture-shadowing.md) | Module-level fixtures that shadow an ancestor conftest fixture (hint) |
| [tests/parameter-dependent-branch](rules/tests/parameter-dependent-branch.md) | Parametrized tests that check an outcome only in a branch on their parameters (hint) |
| [tests/inline-cleanup](rules/tests/inline-cleanup.md) | Cleanup in the `finally` block of a test's own `try` statement (hint) |
| [tests/echoed-expectation](rules/tests/echoed-expectation.md) | Tests whose every outcome check compares a result with a value the test configured (warning) |
| [tests/real-time-wait](rules/tests/real-time-wait.md) | Fixed sleeps in tests, fixtures and the helpers they run (warning) |
| [tests/elapsed-time-assertion](rules/tests/elapsed-time-assertion.md) | Assertions on measured run time (warning) |
| visibility/prefer-private-symbol | Public symbols used only internally or exposed only to tests (warning) |

The mock path list activates `tests/forbidden-mock`. A patch limit of `0` is valid. Globs are relative to the
configuration root, not each test root. `quality_exclude` does not disable mirror
checks or exclude production code. Rule selection, severity overrides, inline
suppressions and debt work normally. Plain checks remain read-only.

The shared analysis recognizes unittest.mock import aliases and the standard
pytest-mock fixtures (`mocker`, `class_mocker`, `module_mocker`, `package_mocker`,
`session_mocker`) on test/fixture functions. Explicit MockerFixture annotations
are also recognized. MonkeyPatch receivers include the standard `monkeypatch`
fixture, explicit annotations, constructors, aliases and `.context()` scopes.
Only its `setattr`/`delattr` attribute replacements count as patches; environment,
mapping and directory setup remain separate. Local shadowing and common
control-flow bindings are respected. Locally declared fixture overrides take
precedence over standard fixture names; external plugin overrides remain unknown.

tests/missing-outcome-check accepts assert other than literal `assert True`, recognized pytest
exception/warning checks, unittest.TestCase assertions, known mock interaction
assertions and imported qualified assertion helpers. A mere unused
`pytest.raises(...)` context object supplies no check. Known Mock/AsyncMock
constructors, simple aliases, default patch context results and explicitly typed
fixtures establish mock receivers; arbitrary methods named `assert_*` do not.
An awaited `asyncio.wait_for(known_event.wait(), timeout=...)` or an equivalent
Event wait inside a timeout context that raises on expiry also supplies
observable lifecycle evidence. `move_on_after` and configured timeout helpers
alone do not. A frozen scheduler clock can still defeat that
deadline. One direct call to an unambiguous, undecorated, non-generator helper in
the same file also supplies evidence, including nested functions and async helpers
executed with `await` or `asyncio.run`. Assertions whose failure could be swallowed
by a try/context scope do not supply helper evidence; known raising timeout
contexts retain it. Uncalled definitions, unexecuted coroutines, imported helper
bodies, fixture execution, callbacks and further helper calls remain unknown.
Positive validation/smoke tests can justify an exception. `assert result`
still counts: this rule detects missing explicit checks, not assertion quality,
reachability or correct behavior. Neither a literal threshold nor syntax proves
that a test protects a requirement.

tests/vacuous-assertion complements outcome recognition: if every recognized check is inside a
possibly empty result loop, or is a positive `assert all(...)` over possibly empty
input, it asks for review. Nonempty literal collections, immutable tuple/string
aliases and literal builtin `range` calls are recognized. Mutable collection
aliases remain unknown because other calls can empty them. An additional independent outcome,
explicit empty-result comparison, or alternative empty case is retained. Prefer
complete generated/expected mappings over loops that check only returned files.
This check does not prove collection cardinality or assertion reachability.
Possibly empty iteration inside a directly executed helper or around its call
retains the same review. An assertion on an unfiltered collection does not prove
that a filtered subset contains any items; prefer expected artifacts or an
explicit check of the collection actually iterated.

tests/vacuous-assertion also reviews checks that only run under a result-dependent `if` or
`match`. An explicit `else` or unguarded catch-all with outcome checks on
every branch is enough. Conditions based only on direct pytest parametrization
or recognized platform and environment reads are exempt.

tests/unbounded-wait checks known subprocess calls for their own timeout, and known asyncio
Event/Task/Future and subprocess Process waits for local guards such as `wait_for`, `asyncio.timeout`,
AnyIO/Trio timeout contexts or configured qualified `timeout_helpers`. Async
cancellation cannot bound a blocking synchronous subprocess. A known loop's
`time` replacement is reported separately because its deadlines may freeze too.
Async processes are recognized from awaited `asyncio.create_subprocess_exec` /
`create_subprocess_shell` and explicit `asyncio.subprocess.Process` annotations.
Each awaited `wait()` or `communicate()` needs its own guard: a preceding bounded
read or `kill()` does not bound the later exit wait.
The same direct helper calls are reviewed for known waits. Findings point at the
operation inside the helper and include its name and call line in JSON. An async
deadline around the caller guards async waits, while synchronous subprocesses
still need their own timeout. Arguments, arbitrary callbacks and transitive
helper execution are not inferred.
External runner deadlines and general task/fixture flow are not resolved.
This rule allows bounded real-boundary polling, `asyncio.sleep(0)` and positive
sleeps. tests/independent-case-loop only suggests parametrization for narrow literal-loop
candidates and avoids common stateful replay, handoff and transaction lifecycles.
Review both heuristics in context before treating their findings as defects.

tests/missing-await-assertion reviews known async interactions checked only through call assertions or
asserted call history. `assert_called_once_with` can pass even when an async
operation was never awaited; use `assert_awaited_once_with` when execution matters.
Direct AsyncMock callables and explicitly async methods on known class specs are
supported, including aliases and consistent local/conftest fixture returns.
Synchronous methods, unknown specs and arbitrary children of an unspecced mock
are not assumed async. An explicit await-history check on the same mock, negative
call checks or `assert_not_awaited` for intentional scheduling preserve that intent.
Simple single-assignment locals can carry history into assertions; inherited or
arbitrarily decorated methods, transitive helpers and general data flow remain
outside scope. A finding concerns an individual test, not the suite's ability to
catch the regression. There is no automatic assertion rewrite.

Enable `tests/duplicate-test-double` to review repeated port doubles.
`rules.tests/duplicate-test-double.min_modules` sets the threshold, which defaults
to three. Enable `tests/missing-mock-spec` to review unspecced collaborator
mocks, or `tests/fixture-shadowing` to review shadowing fixtures.

Enable `tests/stubbed-subject` to find tests that replace part of the object they
test: a method of a project class (`kind: method`, private clocks such as `_now`
included) or a chain through a private attribute (`kind: private_collaborator`),
by attribute assignment, `patch.object` or `monkeypatch.setattr`/`delattr`. The
test must call another method on the same receiver afterwards. Receivers come
from the instance provenance of tests/private-access. Mock receivers, test
classes, spies that call the original and non-callable values are not reported.
Findings group by `seam`, the replaced method or private attribute: inject that
collaborator through the constructor and assert the observable result.

Enable `tests/parameter-dependent-branch` to review parametrized tests whose
`if` or `match` on a parameter encloses an outcome check. Branches that only
prepare input and conditional expressions are not reported.

Enable `tests/echoed-expectation` to find tests that prove nothing: every
outcome check compares a result with a configured mock return value, or reads
back an argument the test passed to a project constructor. Such a test stays
green when the behaviour breaks. Delete it, or assert behaviour that transforms
the input. A single independent check keeps a test, and mock interaction
assertions neither keep nor report it.

Enable `tests/real-time-wait` to find fixed sleeps in tests and fixtures. Wait
for an event, future or queue, or inject a clock; a shorter sleep only makes the
test less reliable. `sleep(0)` and sleeps in fakes that simulate something slow
are not reported. Neither is a sleep in a loop that waits for a state, such as
`while not done: await asyncio.sleep(0.01)`: those loops mostly wait for a
browser, server or database that sends no signal. For a suite that needs real
time to pass, such as browser recordings, add one reasoned `ignore` entry for
its directory instead of a suppression for each sleep.

Enable `tests/elapsed-time-assertion` to find assertions on measured run time.
Assert the events or the number of calls instead, and keep benchmarks in their
own suite. Deadlines such as `assert monotonic() < deadline` are not reported.

Enable `tests/inline-cleanup` to review cleanup in a test's own
`finally` block. Put shared resource setup and teardown in a yield fixture, or
use a context manager for cleanup scoped to one test. Keep test-specific cleanup
that helps explain the scenario.

To review repeated resource lifecycles alone, declare the narrower tests/inline-cleanup
policy. The default threshold for this mode is three tests in one module.

```yaml
rules:
  tests/inline-cleanup: {repeated_cleanup: {min_tests: 3}}
```

This enables one hint per module with a matching group. The JSON evidence
includes every matching group and its test locations. Tests must construct
a local resource and end in a handler-free `try/finally` with a single
zero-argument release call such as `await server.close()`. The factory and
method names and their await forms must match. Fixture-owned values, checks
in or after cleanup and compound cancellation are outside the review.
The names alone cannot prove that resources share an owner. Keep deliberate
lifecycle scenarios together. This policy does not dictate fixture placement.

## Public symbols used by tests

`visibility/prefer-private-symbol` reviews functions such as `drag_gesture` that are used inside their own
module but exposed publicly only to tests. Its finding points at the definition,
suggests `_drag_gesture` and lists the test locations in JSON. Review the rename
and update internal references; prefer testing the public `drag` operation that
calls the helper. Deliberate direct helper tests can retain a reasoned exception
to tests/private-access when that policy is also enabled. Functions in `__all__`, production
re-exports, decorated functions and methods are excluded. Aliased and relative
imports count as production consumers; star imports and escaped module values
conservatively preserve public visibility. External users, packaging entry points
and arbitrary dynamic access remain review limits. Checks do not rename code.

The same rule reviews public attributes such as `worker.pending` when only
tests read them outside the owning class. With `style.public_attribute_boundary: module`, production accesses within
the defining module count as internal. Known constructors, annotations, fixtures and
class re-exports establish test receivers.
Possible production accesses preserve visibility, including unresolved same-named
receivers. Decorated/inherited classes, properties, descriptors, slots and custom
attribute hooks are excluded. Prefer observing public behavior; keep deliberate
public state with a reasoned suppression. See [the rule](rules/visibility/prefer-private-symbol.md) for
scope and limits.

## Test discovery

The scope is the discovered `test_*.py`, `*_test.py` and conftest files. Test
functions use the usual test_ prefix; methods in Test-prefixed classes and direct
unittest.TestCase/IsolatedAsyncioTestCase subclasses are supported. Custom pytest
collection settings and inherited tests are not resolved.

Every other Python file below `project.test_roots`, such as shared fakes,
builders and scenario modules, is test support. Its inline exceptions are
checked like any other, and `api/forbidden-module-import` and
`api/excess-package-import-paths` judge its imports. The test-quality rules do
not read it, it never counts as a mirrored test, and `check --show-coverage`
lists it with the status `test_support`. `project.exclude` removes a file from
both groups.

Transitive fixture and helper effects are not traversed. A fixture
in a permitted shared conftest can therefore introduce mocking into a domain test
without this path policy detecting that dependency. Direct production constructors,
explicit instance annotations and annotated local/conftest fixture returns support
tests/private-access. Consistent known constructor/alias fixture returns and yields are also
recognized, including fixed tuple components when unpacked. Inferred fixture
types carry separate provenance; fixture bodies are never executed. Class fixture
types stay in their own class. Private instance writes are excluded for
immutability probes. Unknown factories, conflicting fixture outputs, arbitrary
attribute types and reflection are not inferred. String target variables and f-strings are outside tests/string-patch-target's
literal check. A passing static report is not evidence that tests ran or protect
their intended behavior.

Patch-count comparisons track individual syntactic calls, including multiplicity,
so accepted debt cannot hide an added or replaced patch. JSON includes policy,
operation locations and a test-quality coverage summary; `smelt context` exposes
the test policy before files are written. No automatic patch or test rewrites occur.

## Evaluate a test-quality change

Use a fixed project snapshot and compare the old/new analyzer on the same policy.
Then execute the chosen pytest boundary and, when justified, introduce a specific
plausible regression in that disposable snapshot. Confirm that the test fails for
the intended reason and still passes with the real implementation. Promote the
small failing example and an intentional valid neighbor into Smelt regressions.
Review false positives and missed cases; a lower finding count alone is no goal.

The optional maintainer runner records this comparison without installing either
version or changing policy. Replace the example paths with your snapshot, baseline
import root and selected test scope:

```bash
uv run python scripts/evaluate.py --config ../application/smelt.yml \
  --baseline ../smelt-0.1.4 --reports ../smelt-evaluation \
  --pytest-target tests/unit
```

Both import roots must contain `smelt/__init__.py`; checkouts and extracted wheels
are supported. Use `--candidate`, `--python`, `--test-python`, `--pythonpath` and
repeatable `--pytest-arg` options when the project uses a separate test environment.
`--select` defaults to the test-quality rules, from `tests/private-access` to
`tests/missing-await-assertion`; use `--select ''` for the adopted policy. Enable new
candidate-only policies in a separate review run; old versions reject unknown
configuration fields. Keep reports outside inspected source roots.

`evaluation.json` contains the configuration SHA256, optional `--source-revision`,
commands, return codes, deadlines, raw logs and added/removed/updated findings,
including multiplicity. Analysis exit 1 means findings and permits comparison.
Runner exit 0 / `complete` means the requested stages completed; without explicit
pytest targets, `pytest.executed` is false. Test failures return 1 / `tests-failed`.
Invalid analysis, malformed output, timeouts or incomplete pytest collection return
2 / `error`; invalid analysis never starts pytest. Neither status proves test
effectiveness, and this runner performs no automatic mutation or source fixes.

For complementary checks use Ruff's annotation and pytest-style rules: ANN201/
ANN202 for return annotations, ANN001 for parameters, N801 for class naming, and
PT011 for selected exception assertions missing a meaningful match/check. The
last rule can be configured for exception names that need these constraints.
Smelt does not enforce class grouping, one assertion/action, a universal ban on
control flow, assertion strength, fixture placement, duplicate test bodies,
network isolation or frozen clocks in this release. Those require separate policy
and evidence; multiple checks can legitimately describe one scenario.

## Mirrored source paths

With `tests.layout: mirror` the path of a test decides: `tests/billing/test_invoice.py`
needs `app/billing/invoice.py`, and a package test `tests/billing/test_billing.py` needs
`app/billing/`. Not every module needs a test, but a test whose source is missing or
elsewhere is an error. The message names the fix where it can: the right directory, the
right file name (`test_session_infrastructure_repository.py` should be named
`test_repository.py`), a neighbouring module with a similar name, or a missing `{root}` in
the pattern.
Imports through package facades count as imports of the module that defines the
name, so `from app.channels.application import ChannelCommands` points at
`application/commands/`. A move needs that evidence (or a test named exactly after its
subject, marked `"evidence": "name"`); a similar file name alone suggests nothing.
Otherwise the JSON lists `expected.candidates`: the imported modules, nearest first, with
the names imported from them, the facade they came through and their mirrored test path.
A test importing two modules of its name (`application/bootstrap.py` and
`infrastructure/bootstrap.py`) gets both as candidates and no move.

`tests.mirror` sets the convention relative to the test root: the default
`{path}/test_{module}.py` drops the root package, `{root}/{path}/test_{module}.py` keeps it,
and `unit/{path}/{module}_test.py` puts tests under `tests/unit/` with a suffix. In a uv
workspace each test root mirrors the package of its own member. Deliberately mirror_exclude
tests go in `tests.mirror_exclude` (e.g. `["tests/e2e/**"]`); `tests.mirror_suffixes: true`
also allows `test_invoice_<topic>.py`.

tests/misplaced-test checks where existing tests live. It does not ask for a test per module:
a file at the mirrored path says nothing about what it checks.

Mirroring repeats file names: `auth/presentation/test_router.py` and
`user/presentation/test_router.py`. pytest's default import mode only tells them apart
inside packages, so without `__init__.py` in the test directories it stops with "import
file mismatch". Prefixing the names (`test_auth_presentation_router.py`) works around that
but breaks the mirror; set the import mode instead, which `smelt init` points out:

```toml
[tool.pytest.ini_options]
addopts = ["--import-mode=importlib"]
```
