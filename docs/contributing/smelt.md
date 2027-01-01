# Smelt policy and review guidance

Harnessed extends the [Smelt House Style](https://github.com/mathisarends/smelt/blob/v0.43.0/docs/policy.md).
Each file says one thing:

| File | Content |
| --- | --- |
| `smelt.yml` | Project roots, style choices and reasoned exceptions |
| `.smelt/architecture.yml` | Layers and import boundaries |
| `.smelt/architecture.py` | The one boundary that needs a [project rule](https://github.com/mathisarends/smelt/blob/v0.43.0/docs/project-rules.md) |
| `.smelt/docs.yml` | Permitted Markdown files and their word limits |
| `.smelt/style.yml` | Managed copy of the House Style, written by `smelt style sync` |
| `.smelt/ruff.toml` | Ruff base of this project, extended by `pyproject.toml` |

## Architecture

Each layer may import the layers below it:

| Layer | Content |
| --- | --- |
| `kernel` | Plugin kernel, standard library only |
| `base` | `harnessed.errors` and `harnessed.tracing`, standard library only |
| `domain` | Contracts and services: models, events, sessions, tools, context, hooks, backends, sandbox |
| `runtime` and `plugins` | The engine and the bundled plugins. Neither imports the other |
| `sdk` | `Agent`, the root package, `harnessed.openai_live` and `harnessed.experimental` |
| `testing` | Test support, never imported by the rest of the SDK |

Each boundary protects something that a review would miss:

- **Kernel and base** stay usable without Pydantic and the rest of the SDK.
- **Plugins** use only what a plugin outside this repository can use. A plugin
  imports neither the runtime nor another plugin, so each can be mounted alone.
- **The built-in loop** imports only `loop` and `options` from
  `harnessed.runtime`. What it needs beyond them, custom loops lack too.
- **PydanticAI** stays in `harnessed.models.pydantic_ai` and the autopilot's
  decision models. The rest of the SDK works with any `Model`.
- **Optional extras** do not load with the public packages. Tests and
  `scripts/check_wheel.py` verify it at runtime.
- **`scripts`** is not part of the wheel, so the package never imports it.

A new package belongs to `sdk` until `layer_modules` places it. Lower layers
cannot import it before that. Annotation-only imports count for boundaries, but
not for cycles. Plugins that `Agent` always mounts, such as `PromptRenderer` and
`SkillTools`, live in `harnessed.runtime`.

Before adding a boundary, name what breaks without it. Do not record today's
imports as a rule.

The facades of `harnessed.output` and `harnessed.runtime` are empty, and those of
`events`, `sessions` and `prompts` are partial, because re-exporting their live
services would close import cycles. Import internal names from the modules that
define them. Hook points have their public home in `harnessed.hooks`.

## Project choices

| Setting | Project convention |
| --- | --- |
| `layout/forbidden-nested-class`, ignored in tests | A test defines the plugin it mounts beside its assertions. |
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
docstring from this repository to a model, so `layout/forbidden-docstring` has no
`readers`. `Extensions` reads the module docstring of extension files an agent writes.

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

Module names share no prefix with their siblings.
YAML files use `.yml`. `.github/workflows/tests.yaml` keeps its name because the
README and published PyPI pages link its status badge.

## Tests

`tests.layout` stays unset to keep topic groups and consumer typing contracts without
mirrored paths. Prefer tests through public behavior and keep independent
reference calculations in test support.

Name each container case with `pytest.param(..., id=...)`. Put a differing
expectation beside its input, and give every expected exception its own case.
Tests wait for an event, a future or an injected clock instead of sleeping, with
a local deadline around polling. `tests/_clock.py` advances the event loop clock,
and `tests/_processes.py` signals the end of a child process.
Move a lifecycle that several tests repeat into a fixture or context manager.

## Documentation

`.smelt/docs.yml` lists the permitted Markdown files by folder and limits the words
outside code blocks. The lowest matching limit applies. Give a new guide its own
limit, and raise a limit only together with the content that needs it.

## Reviewed exceptions

Exceptions in `smelt.yml` name the invariant they protect. Inline exceptions
cover published kernel names, plugins that skip the base initializer and
POSIX-only file walks. `SubmittedRun` learns its
turn after construction. `UnknownAvailability` keeps a literal tag, because
`ToolAvailability` lists only what the tool registry returns. Reflection keeps untyped dictionaries where Python's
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

To upgrade, raise the `smelt-cli` pin, then refresh the House Style, the schema
lines and the bundled skill. Review the diff and compare `smelt config show`
before and after.

```bash
uv lock
uv sync --all-extras
uv run smelt config migrate --write
uv run smelt style sync
uv run smelt skill install --force
uv run smelt style sync --check --active
uv run smelt check --strict-coverage
uv run ruff check --no-fix --no-fix-only
uv run ruff format --check
```
