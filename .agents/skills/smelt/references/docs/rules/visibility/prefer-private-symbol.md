# visibility/prefer-private-symbol

A public symbol has no observed production use beyond its visibility boundary.

- **Category:** visibility
- **Activation:** policy — Enabled when style or a package override sets public_attribute_boundary. Enable by rule setting or --select to check the built-in default.
- **Severity when active:** warning
- **Automatic fix:** none; repair by hand
- **Guide:** Keep implementation details private even when tests use them

## Why

Review module functions, ordinary instance methods, constants, type aliases and data attributes used only internally or from tests. The evidence distinguishes internal use from test-only access. Functions, methods, constants and aliases that nothing uses are left to complexity/unused-definition, which recommends deleting them. Explicit exports, public signatures, uncertain bindings and external attribute use can preserve the public API. The attribute boundary is configurable by class or module. Unscanned consumers, plugins and dynamic access can still require a public name. Check the usage scope before renaming.

## Bad

```python
def normalize(value):
    return value.strip()

def display(value):
    return normalize(value)
```

## Good

```python
def _normalize(value):
    return value.strip()

def display(value):
    return _normalize(value)
```

## How to fix

Check external consumers and collisions, then add a leading underscore and update callers, including tests. Keep intended public APIs with an explicit export, a package contract's public_symbols entry or a reasoned exception.

## Config

- `rules`
- `style.public_attribute_boundary`
- `overrides`
- `architecture.packages.<name>.public_symbols`
- `project.test_roots`

Explain it in the terminal with `smelt explain visibility/prefer-private-symbol`.
