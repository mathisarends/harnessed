# typing/untyped-dict-return

A function declares a dictionary without field types as its result.

- **Category:** typing
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** warning
- **Automatic fix:** none; repair by hand
- **Guide:** Return named records instead of dict[str, Any]
- **Smell:** Callers read string keys that no type checker compares with the producer.
- **No smell:** Keep dictionaries that are the wire format, in a package where the rule is off.
- **Fix:** Name the fields in a dataclass, a Pydantic model or a TypedDict.

## Why

dict[str, Any] switches the type checker off for everyone who reads the result: a misspelled key and a wrong value type both pass. This opt-in rule reports return annotations that hold a dictionary or mapping with string keys and values of Any or object, or a bare dict, anywhere in the type: in a list, a union, an iterator or a quoted annotation. A project alias such as type Payload = dict[str, Any] is followed to its definition, so a name does not hide the dictionary. Typed values such as dict[str, int], keys of another type, TypedDict and types from libraries stay quiet, and so do Callable signatures. Dunder methods, override and overload signatures and the serializers as_dict, asdict, dict, model_dump, to_dict and to_json are skipped. Parameters are not reported: a function that receives parsed JSON stands at a boundary, and once no function returns an untyped dictionary, only those boundaries remain. JSON, OpenAPI and other wire formats are dictionaries by nature, so enable the rule for the packages that should work with named records.

## Bad

```python
from typing import Any

def screen(entry: Entry) -> dict[str, Any]:
    return {'id': entry.id, 'title': entry.title}
```

## Good

```python
from dataclasses import dataclass

@dataclass(frozen=True, slots=True)
class Screen:
    id: str
    title: str

def screen(entry: Entry) -> Screen:
    return Screen(id=entry.id, title=entry.title)
```

## How to fix

Return a frozen dataclass for an internal value, a Pydantic model where the data needs validation or a TypedDict where callers need a mapping, and update the callers that read string keys. Serialize at the boundary. Enable the rule under rules or in the override of one package; turn it off with a reason where a package owns a wire format.

## Config

- `rules`
- `overrides`

Explain it in the terminal with `smelt explain typing/untyped-dict-return`.
