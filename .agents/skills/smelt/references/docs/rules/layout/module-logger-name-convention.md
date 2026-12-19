# layout/module-logger-name-convention

A module logger is bound to a name other than the configured module_logger_name.

- **Category:** layout
- **Activation:** policy — Enabled when style or a package override sets module_logger_name.
- **Severity when active:** error
- **Automatic fix:** none; repair by hand
- **Guide:** Bind the module logger to the configured module_logger_name
- **Smell:** A module binds logging.getLogger(__name__) to a name other than the configured one.
- **No smell:** A logger name that code outside the project imports; keep it with a reasoned suppression or set the name in a package override.
- **Fix:** Rename the module logger to the configured name and update its references; resolve a collision with an existing binding first.

## Why

With one name for module loggers, such as logger or _logger, every module logs the same way and the spelling needs no correction in review. style.module_logger_name sets the name and enables the rule; a package override can set another one. It checks direct module-level assignments of logging.getLogger(__name__), including annotated assignments, unshadowed import aliases and getLogger(name=__name__), and reports each at its binding with the observed and the configured name. Other names passed to getLogger, custom factories, local and conditional assignments, shadowed imports, unresolved targets and names bound more than once in the file are outside scope; a variable is never reported for its name alone. Placement belongs to layout/misplaced-module-logger.

## Bad

```python
# style: {module_logger_name: logger}
import logging

_logger = logging.getLogger(__name__)


def refresh() -> None:
    _logger.info("Refreshing the catalog")
```

## Good

```python
import logging

logger = logging.getLogger(__name__)


def refresh() -> None:
    logger.info("Refreshing the catalog")


# a module that already imported another logger as logger
import logging

from app.audit import logger as audit_logger

logger = logging.getLogger(__name__)
```

## How to fix

Rename the binding to the configured name and update its references, including imports of it in other modules; the name passed to getLogger stays __name__. When the module already binds the configured name, rename that binding first, for example by importing another logger as audit_logger; when it already holds this module's logger, use it and delete the duplicate. No automatic rename is performed, and the check --fix of layout/misplaced-module-logger only moves the statement. Set style.module_logger_name, or the style of a package override, to enable the rule.

## Config

- `style.module_logger_name`
- `overrides`

Explain it in the terminal with `smelt explain layout/module-logger-name-convention`.
