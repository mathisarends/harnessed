# modeling/forbidden-class-affix

A class definition uses a prefix or suffix forbidden by the naming policy.

- **Category:** modeling
- **Activation:** policy — Enabled when style or a package override sets forbidden_class_affixes. Enable by rule setting or --select to check the built-in default.
- **Severity when active:** error
- **Automatic fix:** none; repair by hand
- **Guide:** Name classes after their responsibility without a forbidden prefix or suffix

## Why

BaseService and MessageBase name a position in an inheritance hierarchy rather than the abstraction's responsibility. A responsibility-based name such as Service keeps that implementation choice out of the name. The affix does not itself create dependency coupling, and inheritance can be intentional, so this is an opt-in naming convention rather than a correctness check or an inheritance ban. It checks all class definitions in production modules, including private, nested and local classes. The default forbids Base, including a class named Base. To choose other affixes, set style.forbidden_class_affixes at the project or package level. After leading underscores, a configured prefix must be followed by an uppercase letter or underscore and a suffix must follow a non-empty name. Matching is case-sensitive, so Data, Database and Metadata remain valid with Data configured. An empty list lifts the restriction. Imports, aliases, base-class expressions, function names and test files are outside scope; inheriting from an imported BaseModel is allowed.

## Bad

```python
class BaseRepository:
    ...

class _MessageBase:
    ...

class SqlRepository(BaseRepository):
    ...
```

## Good

```python
class Repository:
    ...

class Message:
    ...

class SqlRepository(Repository):
    ...
```

## How to fix

Choose a name describing the class's responsibility or contract, then update references and deliberate exports. Preserve inheritance where it serves the design. A more specific package rule can disable the convention for compatibility, or a reasoned suppression can preserve a published name. No symbols are renamed automatically. Enable with rules: {modeling/forbidden-class-affix: error}, globally or in a style override, or --select modeling/forbidden-class-affix.

## Config

- `rules`
- `style.forbidden_class_affixes`
- `overrides`

Explain it in the terminal with `smelt explain modeling/forbidden-class-affix`.
