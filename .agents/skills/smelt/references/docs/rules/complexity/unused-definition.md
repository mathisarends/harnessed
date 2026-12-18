# complexity/unused-definition

A function, method, class, constant or type alias has no observed use.

- **Category:** complexity
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** warning
- **Automatic fix:** none; repair by hand
- **Guide:** Delete functions, methods, classes and constants that nothing uses
- **Smell:** Nothing among the analyzed modules, tests and entry points refers to the definition.
- **No smell:** A framework, plugin host or outside consumer uses it by name: keep it with `# smelt: ignore[complexity/unused-definition] -- <consumer>` on the definition.
- **Fix:** Delete the definition; for a class, delete it with its methods.

## Why

Dead code costs reading and maintenance time and misleads agents into extending it. This opt-in review reports public and private module functions, ordinary and static methods, module-level classes, constants and PEP 695 aliases that no analyzed module, test or project entry point refers to. References inside a definition's own body, such as recursion, do not count. A quoted annotation, an import string such as app.plugins:Plugin and a [project.scripts] or [project.entry-points] target do. An unused class is one finding for the class and its methods. Decorated functions, classes with a metaclass, a registering decorator or a third-party ancestor, subclasses of a class with __init_subclass__, explicit exports, public names in a package initializer, names a package contract declares in public_symbols, composition roots and modules or classes that reach names through computed strings are not reported. External consumers, frameworks, plugin hosts and unscanned callers cannot be ruled out; findings expose usage_scope. Deleting one definition can leave another unused, so the next check may find more.

## Bad

```python
def _legacy_format(value):
    return value.upper()

def display(value):
    return value.strip()
```

## Good

```python
def display(value):
    return value.strip()
```

## How to fix

Delete the definition, together with the methods of an unused class. Keep a definition that something outside the analyzed code uses with an explicit export, a public_symbols declaration on its package contract or a reasoned inline exception naming that consumer.

## Config

- `rules`
- `overrides`
- `project.test_roots`
- `architecture.composition_root`

Explain it in the terminal with `smelt explain complexity/unused-definition`.
