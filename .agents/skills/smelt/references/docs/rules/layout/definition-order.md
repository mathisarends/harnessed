# layout/definition-order

Definitions are out of public-first order within modeled execution boundaries.

- **Category:** layout
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** error
- **Automatic fix:** some findings carry a fix
- **Guide:** Put public definitions before private ones, in the configured section order

## Why

Public interfaces should be easy to find. A stable topological order prioritizes configured categories while preserving category order, definition-time reads, rebinding and execution barriers. Function bodies are deferred; decorators, defaults, assignments and eager annotations are not. Future imports and declared Python 3.14+ targets defer annotations. Unions of recognized, unshadowed builtin types (and None) are modeled in eager function annotations for declared Python 3.10+ targets; imported or user-defined types and operator expressions in defaults remain unknown. Overload/property families remain atomic. The builtin property, staticmethod and classmethod decorators, abc.abstractmethod, functools.cached_property and typing final/override only wrap or mark a function; other decorators run at definition time and are pinned. Unknown execution is pinned. With constants_first: true in style.ordering, uppercase module constants bound once to a literal rank ahead of public and private definitions; this wins over constants_exempt. Attribute dictionaries of unambiguous undecorated nested functions are distinct from the enclosing ordered namespace, so vars(local_function) and local_function.__dict__ alone do not block enclosing moves. Nonlocal closure writes alone are also unrelated to module/class definition order. Unknown receivers, globals, locals, vars(), global writes and code/annotation introspection still require review.

## Bad

```python
def _load():
    return 1

def get():
    return _load()
```

## Good

```python
def get():
    return _load()

def _load():
    return 1
```

## How to fix

Review the expected order and execution barriers. Explicit check --fix can apply bounded moves where the package permits safe-only fixes. Imports, unknown execution and a misplaced main guard require manual review. Names and visibility are never rewritten by ordering. Refused sections identify the triggering expression and its source location in fix_blocker and fix_reason; the safety boundary stays in place. Pinned definitions are listed under coverage.ordering[].barriers with check --format json --show-coverage. Dependencies take precedence over public-first order. On Python 3.12/3.13, keep a needed annotations future import when the chosen order uses forward references; typing/redundant-future-annotations retains it.

## Config

- `rules`
- `style.ordering`
- `overrides`
- `project.python_version`

Explain it in the terminal with `smelt explain layout/definition-order`.
