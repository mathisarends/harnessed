# typing/implicit-keyword-contract

A definition or call site hides its keyword contract.

- **Category:** typing
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** warning
- **Automatic fix:** none; repair by hand
- **Guide:** Declare accepted keywords explicitly and pass arguments by name instead of unpacking a mapping

## Why

A caller cannot discover accepted fields or check their types from an unannotated ** parameter or one annotated with Any or object. This opt-in rule recognizes unshadowed imports and aliases. It skips concrete value types, Unpack and ParamSpec annotations, dunder methods, stub bodies and decorators other than classmethod and staticmethod. The definition of a wrapper that only forwards the parameter with ** stays quiet; its call is checked like any other. Nested definitions are reviewed separately. At a call site, the rule reports ** when the callee is a project function, method or class whose parameters or fields are all declared and the type of the unpacked value does not name its keys: Entry(**text.model_dump()), Request(**json.loads(line)), connect(**options). The type checker cannot compare such a mapping with the callee, so a renamed, missing or superfluous field only fails at run time. Re-exports, inherited methods and constructors, cls and self are followed to their definition. The dump of a record is also reported where the project class derives from a library class. A TypedDict, as the annotation of the mapping or the result type of the function that builds it, names the keys and stays quiet. So do callees that are only known at run time or come from a library, callees with an open ** parameter of their own, which the definition is reported for, and models with extra='allow'. Whatever the callee, a single-use dictionary with fixed identifier keys unpacked immediately into one call hides its keyword arguments. Literals passed directly with ** belong to Ruff's PIE804, and conditional dictionary construction is a separate rule.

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

Use explicit keyword-only parameters or a named options model. For an existing keyword contract, declare the keys that callers pass in a TypedDict with total=False, so that an omitted key stays distinct from False, and annotate the ** parameter with Unpack; a call that forwards it is then covered too. At a call, spell out the keyword arguments and preserve evaluation order, validate raw data with model_validate, or give the callee the record itself instead of a copy of its fields. Where a copy must follow every field of a growing record, keep it with a reasoned exception: an explicit list would silently drop a new field that has a default. Review callers before changing a public signature.

## Config

- `rules`
- `overrides`

Explain it in the terminal with `smelt explain typing/implicit-keyword-contract`.
