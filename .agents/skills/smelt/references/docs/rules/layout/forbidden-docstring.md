# layout/forbidden-docstring

A class or function docstring, or a string used as a comment, where the package's docstrings convention forbids it.

- **Category:** layout
- **Activation:** policy — Enabled when style or a package override sets docstrings to interfaces or forbid.
- **Severity when active:** error
- **Automatic fix:** none; repair by hand
- **Guide:** Write docstrings only on interfaces: Protocols and abstract methods
- **Smell:** A docstring paraphrases the name and signature it sits on and drifts from the code, and an attribute docstring is a comment Python discards.
- **No smell:** Under docstrings: interfaces the contracts of Protocols and abstract methods keep their docstrings. A docstring that code reads at runtime stays by listing its decorator or base class in style.docstring_readers; style.attribute_docstring_readers decides separately which bases keep attribute docstrings.
- **Fix:** Move what the docstring says into names, types and tests and delete it, or list the decorator or base class that reads it in style.docstring_readers, or the base that reads attribute docstrings in style.attribute_docstring_readers.

## Why

A docstring is a comment the interpreter keeps. Agents write one for every class and function, paraphrasing the name and the signature, and the paraphrase drifts from the code. When docstrings are restricted, the same prose moves into attribute docstrings: strings after a field that Python discards. The rule does not judge whether a docstring is useful. docstrings: interfaces keeps the contract an interface states for its implementations, because whoever implements or calls it has no code to read: the docstrings of a class deriving from typing.Protocol and of all its members, including attribute docstrings and dunder methods such as __call__, and of an abstract class, one deriving from abc.ABC, using abc.ABCMeta or declaring an abstractmethod, and its abstract methods. Every other class and function docstring and every string statement outside a docstring position is reported, in analyzed production modules and test modules. That includes the concrete methods of an abstract class and the classes and methods that implement an interface, so the contract is written once. docstrings: forbid reports the interfaces too; where layout/missing-interface-docstring is on, it is a configuration error. A docstring that code reads at runtime stays when style.docstring_readers lists the decorator of the function or a base class of the class, directly or through a project class, for example harnessed.tool for tool descriptions or pydantic.BaseModel for schema descriptions; the attribute docstrings of such a class stay too. Where a library reads the class docstring but not the strings after its fields, style.attribute_docstring_readers lists the bases whose subclasses keep attribute docstrings instead, [] for none; a base listed only there does not keep the class docstring. allow exempts a more specific package. Module docstrings belong to layout/module-docstring-convention.

## Bad

```python
class RetryPolicy:
    """Policy that decides how often a request is retried."""

    attempts: int = 3
    """How many attempts are made."""
```

## Good

```python
class RetryPolicy:
    max_attempts: int = 3
```

## How to fix

Say in code what the docstring says: a name that states the purpose, types that carry the meaning of values and a test named after the behavior, then delete the docstring. List decorators and base classes that read docstrings at runtime in style.docstring_readers, and the bases that read attribute docstrings in style.attribute_docstring_readers when they differ. No source is rewritten. Set style.docstrings to interfaces or forbid, or the option in a package override, to enable the rule.

## Config

- `style.docstrings`
- `style.docstring_readers`
- `style.attribute_docstring_readers`
- `overrides`

Explain it in the terminal with `smelt explain layout/forbidden-docstring`.
