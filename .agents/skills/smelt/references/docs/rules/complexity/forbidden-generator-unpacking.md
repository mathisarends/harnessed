# complexity/forbidden-generator-unpacking

A call unpacks a generator expression into positional arguments.

- **Category:** complexity
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** warning
- **Automatic fix:** none; repair by hand
- **Guide:** Name the inputs before passing `*items` to a call or use a loop for a collection operation. Keep concurrent work concurrent
- **Smell:** A call builds and unpacks its positional arguments in one expression.
- **No smell:** For a short, clear transpose with zip, document a local exception with a reason.
- **Fix:** Name the inputs and pass `*items` or use a collection loop, preserving evaluation order and concurrency.

## Why

In `f(*(transform(x) for x in xs))`, readers have to follow both the transformation and the expansion into arguments. Python consumes the generator before entering the function. Smelt reports each call in production code once, at the first such `*`, and records the locations of any others. The check applies to functions, methods and constructors. It skips tests, ordinary generator arguments like `sum(x for x in xs)`, named inputs like `zip(*rows)`, starred list comprehensions, keyword unpacking, collection displays and assignments.

## Bad

```python
async def collect(jobs):
    return await asyncio.gather(
        *(job.task for job in jobs), return_exceptions=True
    )
```

## Good

```python
async def collect(jobs):
    tasks = [job.task for job in jobs]
    return await asyncio.gather(*tasks, return_exceptions=True)
```

## How to fix

Name the inputs and pass `*items`. For a set intersection, consider a loop with `intersection_update` on a fresh set. Pass a generator directly only if the API accepts an iterable. Keep concurrent work concurrent and preserve exception handling. Repair manually because moving expressions can change evaluation order, side effects or whether the code runs at all.

## Config

- `rules`
- `overrides`

Explain it in the terminal with `smelt explain complexity/forbidden-generator-unpacking`.
