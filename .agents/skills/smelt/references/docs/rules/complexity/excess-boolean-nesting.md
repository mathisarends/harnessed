# complexity/excess-boolean-nesting

A condition switches between and/or operators too often on one path.

- **Category:** complexity
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** hint
- **Automatic fix:** none; repair by hand
- **Guide:** Limit switches between and/or operators along each path in a condition
- **Smell:** One path through a condition alternates operators too often.
- **No smell:** Repeated use of one operator, or sibling groups within the limit.
- **Fix:** Name the inner decision and preserve short-circuit evaluation.

## Why

Repeated changes of operator make it harder to follow which alternatives belong together. Count the most switches along any path from the root operator to a term. In `(a or b) and (c or d)` each path switches once. The expression `a and (b or (c and d))` switches twice on the path to `d`. Smelt checks production `if`, `elif` and `while` tests, conditional expression tests, match guards and direct returns from functions annotated `bool` or `'bool'`, including `return bool(expression)`. It uses the spelling of `bool` without resolving aliases or inferring types. Each rule reports a connected condition once. Parentheses and `not` preserve the path through `and` and `or`. Calls and comparisons are single terms. Assignments, unannotated returns and comprehension filters are outside this review.

## Bad

```python
if active and (ready or (cached and not expired)):
    serve()
```

## Good

```python
def cache_is_valid() -> bool:
    return cached and not expired

if active and (ready or cache_is_valid()):
    serve()
```

## How to fix

Name the inner decision. Keep calls behind their original guards so skipped work stays lazy. Set max on the rule or a package override (default 1). A limit of 0 flags every mix of and/or within a connected condition.

## Config

- `rules`
- `overrides`

Explain it in the terminal with `smelt explain complexity/excess-boolean-nesting`.
