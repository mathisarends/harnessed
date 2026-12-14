# idioms/bundled-instance-assignment

An assignment writes multiple direct instance attributes under a separate-assignment convention.

- **Category:** idioms
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** error
- **Automatic fix:** some findings carry a fix
- **Guide:** Assign one instance attribute per statement

## Why

Separate field assignments make object initialization easy to scan and extend. This opt-in package convention reports tuple/list unpacking and chained assignments that write multiple direct attributes of a method's first positional parameter, regardless of its name. It leaves local unpacking and single-field assignments alone. Recognized static/class methods and nested helper bodies are excluded; nested classes are inspected with their own receiver. This is a readability policy, not a logic error.

## Bad

```python
class Inbox:
    def __init__(self, log, control):
        self.log, self.control = log, control
```

## Good

```python
class Inbox:
    def __init__(self, log, control):
        self.log = log
        self.control = control
```

## How to fix

Use one direct instance attribute write per statement. Preserve evaluation timing by unpacking into locals before assigning fields when appropriate. check --fix --unsafe-fixes can split chained writes of a name or constant and same-length tuple or list unpacking into direct fields. Review the change: splitting can repeat a name lookup or write a field before a later value is evaluated.

## Config

- `rules`
- `overrides`

Explain it in the terminal with `smelt explain idioms/bundled-instance-assignment`.
