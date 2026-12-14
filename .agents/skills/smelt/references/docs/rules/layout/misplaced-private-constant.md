# layout/misplaced-private-constant

A private literal constant is declared on an ordinary class instead of its module.

- **Category:** layout
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** warning
- **Automatic fix:** some findings carry a fix
- **Guide:** Declare private literal constants at module level, not on a class

## Why

Implementation constants such as a controller's supported file extensions belong beside the class as private module constants when they do not form part of its object contract. This opt-in convention reports private UPPER_CASE names assigned literal scalars or recursively literal sets, lists, tuples and dictionaries in production class bodies, including annotated, chained and guarded assignments. It checks nested and local classes independently. Classes with bases, decorators or class keywords are excluded conservatively because inheritance, enums, data models and metaclasses can give attributes a class-specific contract. Public names, lowercase fields, dunder names, instance assignments, method locals, calls, comprehensions and values referring to other names are outside scope. This is a placement convention; syntax alone cannot prove that callers never override or mutate an attribute.

## Bad

```python
class DownloadController:
    _DOWNLOADABLE_EXTENSIONS = {".pdf", ".zip"}

    def supports(self, extension: str) -> bool:
        return extension in self._DOWNLOADABLE_EXTENSIONS
```

## Good

```python
_DOWNLOADABLE_EXTENSIONS = {".pdf", ".zip"}


class DownloadController:
    def supports(self, extension: str) -> bool:
        return extension in _DOWNLOADABLE_EXTENSIONS
```

## How to fix

Move the constant to the same module with a leading underscore, then update class-qualified and instance-qualified reads to use the constant name directly. Check name collisions, initialization order, name mangling, mutation, subclass overrides and external consumers before moving it. Keep intentional class contracts with a reasoned suppression or package override. Enable rules: {layout/misplaced-private-constant: error} to block the convention, or --select layout/misplaced-private-constant to review it. check --fix --unsafe-fixes moves a single-target assignment of a top-level class above it and rewrites the reads when every read goes through the class or a method's receiver and the module does not otherwise use the name.

## Config

- `rules`
- `overrides`

Explain it in the terminal with `smelt explain layout/misplaced-private-constant`.
