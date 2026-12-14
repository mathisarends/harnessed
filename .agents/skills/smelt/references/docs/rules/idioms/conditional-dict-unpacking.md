# idioms/conditional-dict-unpacking

A dictionary unpacks a conditional expression with **.

- **Category:** idioms
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** warning
- **Automatic fix:** none; repair by hand
- **Guide:** Build optional dictionary fields explicitly or use a model serializer
- **Smell:** Readers have to reconstruct which fields exist from conditional ** expansions.
- **No smell:** Keep a required single expression with a reasoned local exception.
- **Fix:** Express optional fields explicitly and preserve key precedence and omission semantics.

## Why

Optional fields are easy to miss among conditional expansions. This opt-in rule reports a dictionary literal once, at its first conditional expansion, even when both branches supply fields. Ordinary merges, conditional values of named keys and call arguments are outside its scope.

## Bad

```python
payload = {"id": key, **({"age": age} if age is not None else {})}
```

## Good

```python
payload = {"id": key}
if age is not None:
    payload["age"] = age
```

## How to fix

Use explicit branches or a model serializer with the same omission semantics. Preserve evaluation order, duplicate key precedence and the distinction between missing, None and falsy values.

## Config

- `rules`
- `overrides`

Explain it in the terminal with `smelt explain idioms/conditional-dict-unpacking`.
