# modeling/prefer-str-enum-dispatch

Branches compare an input with strings also spelled elsewhere in the package.

- **Category:** modeling
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** hint
- **Automatic fix:** none; repair by hand
- **Guide:** Consider a shared StrEnum when dispatch repeats project-owned strings used elsewhere
- **Smell:** A misspelled protocol value falls through to the fallback branch without an error.
- **No smell:** Keep one-off dispatches and strings required by an external contract.
- **Fix:** Name the compared values in a StrEnum and compare with its members.

## Why

A decoder that checks relative == 'bridge/devices', 'bridge/groups' and 'bridge/state' spells protocol values that a publisher spells again. When one side changes, a typo drops the message into the fallback branch without an error. This opt-in review reports one finding at the first branch when at least three distinct string literals are compared with == against the same name or attribute chain, such as relative or self.kind. It reads one if/elif chain, consecutive if guards without elif or else whose body ends in return, raise, continue or break, and a match statement with string literals in at least two cases. One case accepting every value together stays quiet. Any other statement, test or subject ends a run of guards, and so does a guard that can fall through. Dispatches on the same set of values in one module share a finding at the first site, with the other lines listed in source order. The same root package must also contain one StrEnum covering every value, a dispatch on exactly the same set in another function or module, or calls in another module that pass all the values in one positional slot. The enum must be local or already available through a direct, unconditional module-level import of the type or its module. Ambiguous matches, missing imports and imports blocked by layer, feature, composition, importer or package rules end the search. Calls must share a module, enclosing class and dotted callee spelling. A literal or a complete path after the same interpolated base and slash counts. Spelling alone cannot prove the callee or who owns the values. Prefix and suffix tests, membership tests, comparisons with enum members and subjects that are not a name are not counted. A parameter or self attribute annotated with anything but str, such as a Literal or an enum, already names its values and is not reported. Where typing/prefer-narrow-string-parameter reports the compared parameter, that rule gives the advice instead. Declared Python minima before 3.11, which have no StrEnum, are excluded, and tests are not reported.

## Bad

```python
# publisher.py
def subscribe():
    listen('bridge/devices')
    listen('bridge/groups')
    listen('bridge/state')

# decoder.py
def route(relative: str, payload: bytes) -> list[Event]:
    if relative == 'bridge/devices':
        return devices(payload)
    if relative == 'bridge/groups':
        return groups(payload)
    if relative == 'bridge/state':
        return state(payload)
    return []
```

## Good

```python
# topics.py
class BridgeTopic(StrEnum):
    DEVICES = 'bridge/devices'
    GROUPS = 'bridge/groups'
    STATE = 'bridge/state'

# publisher.py
from .topics import BridgeTopic

def subscribe():
    listen(BridgeTopic.DEVICES)
    listen(BridgeTopic.GROUPS)
    listen(BridgeTopic.STATE)

# decoder.py
from .topics import BridgeTopic

def route(relative: str, payload: bytes) -> list[Event]:
    match relative:
        case BridgeTopic.DEVICES:
            return devices(payload)
        case BridgeTopic.GROUPS:
            return groups(payload)
        case BridgeTopic.STATE:
            return state(payload)
    return []
```

## How to fix

If the project owns these values, name them in a StrEnum next to the protocol or model that owns them, compare with its members and let the code that produces the values use the same members. When the finding names an existing StrEnum that holds every value, compare with its members. Keep the exact strings as member values and keep the parameter a str when it receives open input. StrEnum(value) raises on an unknown value, so keep the branch for other input and the order of the tests. A member compares equal to its string, so the dispatch keeps its behavior. Check the other site before sharing a type. Keep strings when a third-party contract requires them. No automatic rewrite is performed.

## Config

- `rules`
- `overrides`
- `project.python_version`

Explain it in the terminal with `smelt explain modeling/prefer-str-enum-dispatch`.
