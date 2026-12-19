# complexity/excess-boolean-terms

A condition combines more terms than the configured limit.

- **Category:** complexity
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** hint
- **Automatic fix:** none; repair by hand
- **Guide:** Keep conditions within the term limit by naming separate decisions
- **Smell:** One condition joins more terms than the configured maximum.
- **No smell:** A short condition or an ordinary value fallback.
- **Fix:** Name a cohesive test or use an early exit without changing evaluation order.

## Why

A long condition can hide separate decisions. Count each operand at the leaves of an and/or expression, including repeated operands. For example, `a and not (b or c)` has three terms. Smelt checks production `if`, `elif` and `while` tests, conditional expression tests, match guards and direct returns from functions annotated `bool` or `'bool'`, including `return bool(expression)`. It uses the spelling of `bool` without resolving aliases or inferring types. Each rule reports a connected condition once. Parentheses and `not` preserve the path through `and` and `or`. Calls and comparisons are single terms. Assignments, unannotated returns and comprehension filters are outside this review.

## Bad

```python
if loaded and has_body and not (busy or limited or animating) and quiet:
    publish()
```

## Good

```python
def ready_to_publish() -> bool:
    if not loaded or not has_body or busy or limited or animating:
        return False
    return quiet

if ready_to_publish():
    publish()
```

## How to fix

Name a group of tests that answers one question, or handle a separate failure case with an early exit. Keep short-circuit evaluation and side effects in order. Set max on the rule or a package override (default 5, minimum 1).

## Config

- `rules`
- `overrides`

Explain it in the terminal with `smelt explain complexity/excess-boolean-terms`.
