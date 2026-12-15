# typing/literal-duplicates-enum

A multi-value Literal type repeats the values of a project StrEnum.

- **Category:** typing
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** hint
- **Automatic fix:** none; repair by hand
- **Guide:** Annotate with the StrEnum instead of repeating its values in a Literal
- **Smell:** One value set has two definitions that can drift apart.
- **No smell:** Keep a Literal that only shares its spelling with the enum or must not import it; suppress it with that reason.
- **Fix:** Annotate with the listed enum, or with Literal[Enum.MEMBER] for one variant.

## Why

An enum and a Literal that list the same strings are two definitions of one value set. A value added to the enum is missing from the Literal until someone notices, and callers convert between the two with .value or raw strings. This opt-in hint compares each Literal of two or more strings with the member values of the StrEnum classes in the same root package and reports an exact match, once per file and value set. It recognizes uniquely bound top-level classes that inherit directly from enum.StrEnum, with string, standard auto() and member-alias values, and the Literal forms of typing/duplicate-literal-type. Classes with a custom _generate_next_value_ are excluded, as are subsets, single-value Literals, other enum types, test files and enums of another root package. Equal values can still name unrelated concepts, so every matching enum is listed for review.

## Bad

```python
from enum import StrEnum
from typing import Literal

class OrderSide(StrEnum):
    BUY = "buy"
    SELL = "sell"

def fee(side: Literal["buy", "sell"]) -> int:
    return 1 if side == "buy" else 2
```

## Good

```python
from enum import StrEnum

class OrderSide(StrEnum):
    BUY = "buy"
    SELL = "sell"

def fee(side: OrderSide) -> int:
    return 1 if side is OrderSide.BUY else 2
```

## How to fix

Annotate with the enum when both describe the same concept; validation frameworks such as Pydantic still accept the raw strings at the boundary. Use Literal[Enum.MEMBER] for a single variant. Keep the Literal where the enum cannot be imported without breaking a boundary, or where the values only coincide, and suppress that finding with the reason. No automatic rewrite is performed; analyzed code is never executed.

## Config

- `rules`
- `overrides`

Explain it in the terminal with `smelt explain typing/literal-duplicates-enum`.
