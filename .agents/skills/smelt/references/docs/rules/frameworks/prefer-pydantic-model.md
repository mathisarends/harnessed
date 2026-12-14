# frameworks/prefer-pydantic-model

A package that prefers validated models declares a TypedDict.

- **Category:** frameworks
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** hint
- **Automatic fix:** none; repair by hand
- **Guide:** Prefer Pydantic models for validated inputs and keep TypedDict for required mapping contracts
- **Smell:** An input contract relies on unvalidated dictionary fields.
- **No smell:** Keep TypedDict for Unpack or an external mapping contract and record that reason locally.
- **Fix:** Validate the input with a Pydantic model and preserve the external representation.

## Why

A TypedDict declaration alone provides no runtime input validation. Enable this opt-in review in packages that own validated inputs. It recognizes top-level classes directly inheriting TypedDict and single-name assignments to the functional constructor from typing or typing_extensions, including unshadowed import aliases. It skips indirect bases, dataclasses, ordinary dictionaries and unresolved names. It cannot infer whether a consumer needs a mapping or validates elsewhere.

## Bad

```python
from typing import TypedDict

class UserInput(TypedDict):
    name: str
```

## Good

```python
from pydantic import BaseModel

class UserInput(BaseModel):
    name: str

def read_user(raw: object) -> UserInput:
    return UserInput.model_validate(raw)
```

## How to fix

Use the project's Pydantic base and validate incoming data at the boundary. Review required fields, aliases, serialization and consumers before changing a mapping to an object.

## Config

- `rules`
- `overrides`

Explain it in the terminal with `smelt explain frameworks/prefer-pydantic-model`.
