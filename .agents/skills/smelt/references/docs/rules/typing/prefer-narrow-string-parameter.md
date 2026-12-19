# typing/prefer-narrow-string-parameter

A private method branches on a str parameter that only receives literals.

- **Category:** typing
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** hint
- **Automatic fix:** none; repair by hand
- **Guide:** Annotate a str parameter that only takes a fixed set of values with a Literal or StrEnum
- **Smell:** A misspelled value type-checks and silently takes the wrong branch.
- **No smell:** Keep str where the values are open input and the calls only sample them.
- **Fix:** Annotate the parameter with a Literal or StrEnum of the supported values.

## Why

_move(self, command: str) accepts every string, so a typo such as 'OPNE' passes the 'STOP' guard and takes the wrong branch without an error. This opt-in review reports a parameter annotated as str when the method compares it with a string literal, a collection of them or a match case, and every call passes it one of at least three distinct literals. It reads private instance methods without decorators, including async ones, that their own class calls as self._name(...), binding positional and keyword arguments alike. The observed calls do not prove the full contract, so the rule stays quiet when a call passes a variable, leaves the argument to its default or unpacks *args or **kwargs, when the method is referenced without a call, from another class or from another module, when the method is defined twice, when the parameter is assigned again and when any class in the project derives from the method's class. Public methods, which accept open input such as device-defined modes, and tests are not reported.

## Bad

```python
class Cover:
    async def open(self) -> None:
        await self._move('OPEN')

    async def close(self) -> None:
        await self._move('CLOSE')

    async def stop(self) -> None:
        await self._move('STOP')

    async def _move(self, command: str) -> None:
        if command == 'STOP':
            ...
```

## Good

```python
class CoverCommand(StrEnum):
    OPEN = 'OPEN'
    CLOSE = 'CLOSE'
    STOP = 'STOP'

class Cover:
    async def open(self) -> None:
        await self._move(CoverCommand.OPEN)

    async def _move(self, command: CoverCommand) -> None:
        if command is CoverCommand.STOP:
            ...
```

## How to fix

If the reported values are the supported ones, annotate the parameter with a Literal of them, or with a StrEnum when other code shares the values, and update every call in the same change. Keep the serialized strings: a StrEnum member compares and serializes as its value. Leave the parameter a str when it accepts open input that the calls only sample. No automatic rewrite is performed.

## Config

- `rules`
- `overrides`

Explain it in the terminal with `smelt explain typing/prefer-narrow-string-parameter`.
