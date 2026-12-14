# complexity/excess-constructor-parameters

An explicit constructor takes more parameters than the configured limit.

- **Category:** complexity
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** hint
- **Automatic fix:** none; repair by hand
- **Guide:** Keep explicit constructor parameter counts within the configured limit

## Why

A long construction signature can expose several responsibilities or a group of values that travels together. This opt-in hint counts positional and keyword-only parameters in explicit production __init__ methods, excluding the receiver and variadics. It counts all parameter roles. Generated constructors, recognized override and overload decorators, and classes with directly imported external bases are outside the check. The hint cannot judge whether fields or collaborators should be grouped. The limit defaults to eight.

## Bad

```python
class Service:
    def __init__(self, *, store, cache, clock, log, metrics, auth, users, mail, queue): ...
```

## Good

```python
class Service:
    def __init__(self, *, store, runtime: RuntimeServices): ...
```

## How to fix

Look for cohesive groups of parameters or separable responsibilities. Tune the rule entry's max by package when legitimate constructors need a different limit.

## Config

- `rules`
- `overrides`

Explain it in the terminal with `smelt explain complexity/excess-constructor-parameters`.
