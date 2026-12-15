# typing/implicit-keyword-contract

A definition or call site hides its keyword contract.

- **Category:** typing
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** warning
- **Automatic fix:** none; repair by hand
- **Guide:** Declare accepted keywords explicitly and pass fixed arguments by name

## Why

A caller cannot discover accepted fields or check their types from an unannotated ** parameter or one annotated with Any or object. This opt-in rule recognizes unshadowed imports and aliases. It skips concrete value types, Unpack and ParamSpec annotations, dunder methods, stub bodies and decorators other than classmethod and staticmethod. Simple wrappers that only forward the parameter with ** stay quiet. Nested definitions are reviewed separately. At a call site, a single-use dictionary with fixed identifier keys unpacked immediately into one call hides its keyword arguments. Reused mappings, dynamic keys and forwarding stay valid. Conditional dictionary construction is a separate rule.

## Bad

```python
def user_name(**fields: object):
    return fields["name"]
```

## Good

```python
def user_name(*, name: str) -> str:
    return name
```

## How to fix

Use explicit keyword-only parameters or a named options model. Use Unpack with a TypedDict for an existing keyword contract. At a call, spell out fixed keyword arguments and preserve evaluation order. Review callers before changing a public signature.

## Config

- `rules`
- `overrides`

Explain it in the terminal with `smelt explain typing/implicit-keyword-contract`.
