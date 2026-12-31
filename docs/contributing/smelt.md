# Smelt policy and review guidance

Harnessed extends the [Smelt Policy](https://github.com/mathisarends/smelt/blob/v0.42.0/docs/policy.md),
the shared settings of the maintainer's Python projects. `.smelt/base.yml` is a
managed copy: `smelt policy sync` writes it, and nobody edits it by hand.
`smelt.yml` holds what only this project knows: its layers, package APIs,
exception base, document budgets and reasoned exceptions. Smelt does not manage
Ruff. `.smelt/ruff.toml` holds the Ruff base, and `pyproject.toml` extends it.

## Architecture policy

Every production module belongs to a layer. Strict coverage rejects code outside
that policy. `scripts` is a composition root: it may use every layer, and the
package never imports it. It follows the same rules as the package, except that
it may raise builtin exceptions.

The kernel uses the standard library only. Model contracts and events sit above
it, followed by the engine layers `state`, `plugin_api`, `features`, `hooks`,
`runtime` and `session`. Production never imports testing. The most specific module prefix
wins, so `harnessed.events` owns the vocabulary and the event registry, while
`harnessed.events.stream` belongs to `state` because it ends with the run result.

Place a module in the package of its layer before adding a `layer_modules` entry.
Plugins that `Agent` always mounts, such as `PromptRenderer` and `SkillTools`,
live in `harnessed.runtime`.

Import analysis includes `TYPE_CHECKING` edges and transitive paths. Cycles are
errors between layers and between modules; annotation-only edges count for
boundaries but not for cycles.

`architecture.third_party` says which layer or module may import which
library. An entry for a module reserves the library for it. Pydantic is open to
every layer; `.smelt/rules/stdlib.py` keeps it out of the kernel and tracing. The `session` layer
keeps `harnessed.runtime.session` for composition and OpenAI Live.
`architecture.optional_imports` lists the entry points that import without each
extra; the subprocess tests and `scripts/check_wheel.py` verify it at runtime.

Each immediate child of `harnessed.plugins` is a feature. Plugins cannot
import another feature. The workspace plugins select backends and register
their services. File and shell tools consume those services independently.

`harnessed.backends` owns the service contracts and local implementations.
`harnessed.sandbox` uses the contracts to run the isolated worker and holds the
Docker and Bubblewrap implementations. Neither layer imports workspace plugins. `harnessed.openai_live` owns the voice agent.

The [project rule](https://github.com/mathisarends/smelt/blob/v0.42.0/docs/project-rules.md)
`project/react-loop-contract` in `.smelt/rules/runtime.py` holds the built-in
loop to the contract custom loops use. `harnessed.runtime.react_loop` imports
only `loop` and `options` from its own package.

The repository has no example scripts. Guides show usage in short snippets, and
tests cover behavior. `project/no-examples` in `.smelt/rules/examples.py` rejects
modules named after examples. Strict coverage and `tests/test_repository.py`
reject a top-level `examples/` directory.

### Package facades

Each public name has one import home. In `harnessed.models`, `harnessed.tools`,
`harnessed.context` and `harnessed.approvals`, a name with three outside
importers must be exported, and a module that reaches into three of the
package's modules must use the facade. `architecture.canonical_exports` records
hook points whose home is `harnessed.hooks`.

The other facades stay partial on purpose. `harnessed.output` and
`harnessed.runtime` have empty initializers. Re-exporting the live services of
`events`, `sessions` and `prompts` would close import cycles. Import their
internal names from the canonical modules.

## Deviations from the base

| Setting | Project convention |
| --- | --- |
| `complexity/excess-module-imports`, limit 20 instead of 10 | Engine modules import narrow services from their canonical modules. Layers, reserved libraries and facade thresholds bound the coupling. The session composes more services and is listed under `ignore`. |
| Ruff `line-length`, 100 instead of 88 | The code base was written for 100 columns. |
| Ruff `max-complexity`, 12 instead of 10 | About twenty functions lie between the two limits. |
| Ruff `ANN`, `SLF001` and `TID253` in addition | Public signatures are typed, private members stay private, and PydanticAI and YAML load only inside functions. |

`harnessed.kernel` and the sandbox worker raise builtin exceptions, because both
run without the rest of the SDK. The kernel's cooperating classes share private
state within their package.

## Source conventions

Import modules of the same package and its direct subpackages with one leading
dot. Use absolute imports for everything else.

Names, types and tests carry what a comment would. Tool directives stay and give
their reason after ` -- `. Only Protocols, abstract classes and their abstract
methods have docstrings. Text the model reads is explicit data, such as
`@tool(description=...)` or `Field(description=...)`. Harnessed never sends a
docstring from this repository to a model, so `style.docstring_readers` stays
unset. `Extensions` reads the module docstring of extension files an agent writes.

Production code raises subclasses of `HarnessedError`. Each class also derives
from the builtin it refines, so `except ValueError` keeps working. Filesystem
backends raise `FileNotFoundError`, `IsADirectoryError` and `NotADirectoryError`
as part of their contract.

Dataclasses are frozen and slotted. Slots change two things: `Cls.field` returns
a descriptor instead of the default, and `super()` without arguments fails in
their methods on Python 3.12 and 3.13. An object whose state changes is an
ordinary class.

A dictionary with a fixed shape becomes a dataclass, a Pydantic model or, for a
JSON document built as a literal, a `TypedDict`. JSON whose keys someone else
decides is typed as `JSONMapping` or `Mapping[str, JSONValue]`.

Pydantic unions discriminate on `type`. `ToolReport` keeps `availability`, a
documented public result field, and stored approvals keep the `kind` of
`ExecutionContext`. `HistoryEntry` also reads the `role` of messages
stored before the rename.

Module names have at most two parts and share no prefix with their siblings.
YAML files use `.yml`. `.github/workflows/tests.yaml` keeps its name because the
README and published PyPI pages link its status badge.

## Tests

`tests.layout: none` keeps topic groups and consumer typing contracts without
mirrored paths. Prefer tests through public behavior and keep independent
reference calculations in test support.

Name each container case with `pytest.param(..., id=...)`. Put a differing
expectation beside its input, and give every expected exception its own case.
Tests wait for an event, a future or an injected clock instead of sleeping, with
a local deadline around polling. `tests/_clock.py` advances the event loop clock,
and `tests/_processes.py` signals the end of a child process.
Move a lifecycle that several tests repeat into a fixture or context manager.

## Documentation

`docs.allow` lists the permitted Markdown files. A new guide in `docs/guides/` is
covered; name any other new page there.

Every page selected by `docs.markdown` has a budget for its words outside code
blocks. Raise a guide's budget only together with the content that needs it. The
base limits README files to 400 words, `AGENTS.md` and `CLAUDE.md` to 150.

## Reviewed exceptions

Exceptions in `smelt.yml` name the invariant they protect. Inline exceptions
cover published kernel names, plugins that skip the base initializer and
POSIX-only file walks. `SubmittedRun` learns its
turn after construction. Reflection keeps untyped dictionaries where Python's
object model decides the keys. Two discriminated unions keep their field names,
as described under [source conventions](#source-conventions).

Name one full `family/finding` rule on the reported statement and give the
reason after `--`. When the statement has no room, put the comment on its own line
directly above it. Exceptions for up to three places belong in the code, not in
`smelt.yml`.

```python
class PluginBase:  # smelt: ignore[modeling/forbidden-class-affix] -- Stable kernel facade name.
    ...
```

An entry with the reason "Smelt bug, fix pending" is temporary.
`meta/unused-suppression` reports it once the fix is released.

## Working loop

```bash
uv run smelt check --changed --base origin/main
uv run smelt check --diff
uv run prek run --all-files
```

`context <module-or-path> --verbose` shows the settings that apply to a file.
`check --diff` previews safe fixes and `--fix` applies them. Review
`--unsafe-fixes` and `--suggestions` by hand: they can change evaluation order or
every call site. The Git hook and CI check the whole project with the locked
tool.

To upgrade, raise the `smelt-cli` pin, then refresh the managed base, the
schema line of `smelt.yml` and the bundled skill. Review the diff and delete
settings that `policy check --active` lists as redundant.

```bash
uv lock
uv sync --all-extras
uv run smelt policy sync
uv run smelt config migrate --write
uv run smelt check --select meta/unused-suppression --fix
uv run smelt skill install --force
uv run smelt policy show
uv run smelt policy check --active
uv run ruff check --no-fix --no-fix-only
uv run ruff format --check
uv run smelt check
```
