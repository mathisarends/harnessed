# frameworks/forbidden-settings-default

An environment-backed settings field declares a fallback value.

- **Category:** frameworks
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** warning
- **Automatic fix:** none; repair by hand
- **Guide:** Declare settings fields without defaults
- **Smell:** Missing configuration starts the process with a value nobody chose for it.
- **No smell:** Keep a default that is the same in every environment by design; suppress it with that reason.
- **Fix:** Remove the default and set the value in each environment.

## Why

A default on a settings field turns missing configuration into a silent choice: a deployment that forgets the variable starts with the value of another environment. Projects that want configuration to fail at startup declare every field as required. Enable this opt-in rule when that is the policy; a default is ordinary Pydantic otherwise. It recognizes top-level, undecorated classes that reach BaseSettings from pydantic_settings, pydantic or pydantic.v1, including through project base classes, re-exports and other modules. It reports annotated fields with a value, including a constructed object such as SecretStr(...), and Field calls with a default or default_factory. Field without a default, an ellipsis, model_config, private attributes and ClassVar annotations are not defaults. Calls of lowercase functions, Annotated metadata, unpacked arguments, defaults inherited from a model that is not a settings class, star imports and rebound names are outside this check. Values are never included in diagnostics.

## Bad

```python
from pydantic_settings import BaseSettings

class Settings(BaseSettings):
    database_url: str = "sqlite:///local.db"
```

## Good

```python
from pydantic_settings import BaseSettings

class Settings(BaseSettings):
    database_url: str
```

## How to fix

Remove the default and state the value in each deployment and in the development and test environment files. Keep a nullable field required as well, so that its absence is a decision. Removing a default makes startup fail where the variable is missing, so provide the values first. Suppress a deliberate fallback with a reason. No automatic rewrite is performed; package overrides can restrict adoption.

## Config

- `rules`
- `overrides`

Explain it in the terminal with `smelt explain frameworks/forbidden-settings-default`.
