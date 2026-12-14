# complexity/excess-attribute-depth

Review a method call reached through multiple instance attributes.

- **Category:** complexity
- **Activation:** policy — Enabled when style or a package override sets navigation. Enable by rule setting or --select to check the built-in default.
- **Severity when active:** hint
- **Automatic fix:** none; repair by hand
- **Guide:** Call methods on direct collaborators, not through chains of instance attributes
- **Smell:** A method reaches through one stored collaborator into another, so it depends on how they are wired.
- **No smell:** Navigating the namespaces of an SDK client, or reading values from a settings or record object. Declare such types once under style.navigation (namespace_types, instance_factories) instead of suppressing each call.
- **Fix:** Inject the collaborator the method needs, or ask the direct collaborator to perform the operation; a local variable alone changes nothing.

## Why

An instance method that reaches through several stored collaborators depends on their internal arrangement. This opt-in Law of Demeter review reports calls with at least two consecutive attribute accesses from the instance receiver before the first method call, such as self.browser.input.motor(). One finding covers a whole receiver call chain. Direct collaborator calls, pure data reads and fluent chains starting from a direct collaborator are excluded. Module objects stored from unshadowed imports or declared as ModuleType, explicit SimpleNamespace trees, and typed dataclass/Pydantic record paths ending in known containers or values are namespaces rather than collaborator graphs. Known pathlib parent paths and subprocess pipes also retain their standard APIs. Namespace evidence comes from annotations, direct constructor assignments and property return annotations; analyzed imports and re-exports are followed without executing code. Every intermediate object must be a known namespace or value: a record containing a service does not exempt navigation into that service. Names such as api, client, get or append alone exempt nothing. Unknown SDK types and dynamic property/data flow remain review limitations unless the navigation option declares namespace_types or instance_factories for them. Decorated and implicit class/static methods, nested helper bodies, comprehensions, receiver rebinding and navigation through parameters, aliases or subscripts are outside the review. This is a bounded review, not proof of a design defect. When namespace evidence is incomplete, the finding includes the declared/constructed root type and the unresolved step. These are review inputs for an agent, not proof that the API is poorly designed. Inspect the public API contract before choosing a refactor; an intentional namespace can be a valid conclusion.

## Bad

```python
class Controller:
    def aim(self, width, height):
        return self.browser.input.motor().aim(width, height)
```

## Good

```python
class Controller:
    def __init__(self, motor):
        self.motor = motor

    def aim(self, width, height):
        return self.motor.aim(width, height)
```

## How to fix

Review whether the caller should receive the needed collaborator directly or ask its direct collaborator to perform the operation. A local variable alone does not reduce structural coupling. Preserve factory/property evaluation and object lifetimes; repeated lookups need not return the same object. Keep intentional API navigation with a package rules override set to off or a reasoned complexity/excess-attribute-depth suppression. No automatic rewrite is performed. Enable with rules: {complexity/excess-attribute-depth: hint}, globally or in a package override, or --select complexity/excess-attribute-depth.

## Config

- `rules`
- `style.navigation`
- `overrides`

Explain it in the terminal with `smelt explain complexity/excess-attribute-depth`.
