# typing/untyped-dict-field

A record declares a dictionary without field types as one of its fields.

- **Category:** typing
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** warning
- **Automatic fix:** none; repair by hand
- **Guide:** Give nested data a record of its own instead of dict[str, Any]
- **Smell:** A typed record carries a part that no type checker looks into.
- **No smell:** Keep opaque JSON as dict[str, JsonValue], and external schemas in a package where the rule is off.
- **Fix:** Name the content in a dataclass, a Pydantic model or a TypedDict.

## Why

A record names its fields so that readers and the type checker know them. A field of dict[str, Any] gives that up for everything below it, and it is where an untyped dictionary moves when no function may return one. This opt-in rule reads the fields of dataclasses, attrs classes, Pydantic models, NamedTuple, TypedDict and msgspec.Struct, also where a class gets them through project base classes. It reports the same types as typing/untyped-dict-return: a dictionary or mapping with string keys and values of Any or object, or a bare dict, anywhere in the annotation and behind a project alias. ClassVar and InitVar, private attributes of Pydantic models and dunder names stay quiet, and so do the attributes of other classes, which are internal state. Arguments of a tool call, JSON Schema, metadata and the payloads of an external API have keys that someone else decides. In such a field, dict[str, JsonValue] states that the content is JSON and makes readers check a value before they use it; it is not reported. Enable the rule for the packages that should work with named records.

## Bad

```python
from dataclasses import dataclass
from typing import Any

@dataclass(frozen=True)
class Customer:
    name: str
    address: dict[str, Any]
```

## Good

```python
from dataclasses import dataclass

@dataclass(frozen=True)
class Address:
    street: str
    city: str

@dataclass(frozen=True)
class Customer:
    name: str
    address: Address
```

## How to fix

Declare the content as a record of its own, or reuse the one its producer already has. Where someone else decides the keys, use dict[str, JsonValue] from Pydantic or a JSON type of the project. Review stored data before a Pydantic model starts to validate a field it used to pass through. Enable the rule under rules or in the override of one package; turn it off with a reason where a package mirrors an external schema.

## Config

- `rules`
- `overrides`

Explain it in the terminal with `smelt explain typing/untyped-dict-field`.
