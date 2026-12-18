# layout/forbidden-comment

A comment where the package's comments convention forbids it.

- **Category:** layout
- **Activation:** policy — Enabled when style or a package override sets comments to forbid.
- **Severity when active:** error
- **Automatic fix:** none; repair by hand
- **Guide:** Write no comments; say it in names, types and tests
- **Smell:** Prose in a comment explains or excuses code that could say it itself, and the excuse is copied to the next workaround.
- **No smell:** A tool directive in its own syntax, a shebang, an encoding line and a license header stay; any other exception is a scoped ignore entry in smelt.yml with its reason.
- **Fix:** Move what the comment says into a name, a type, a test, smelt.yml, an issue or the commit message, and keep a tool directive alone.

## Why

Comments are where code explains or excuses itself. A comment that justifies a workaround is copied next to the next workaround, and prose drifts from the code it describes. Smelt cannot judge whether a comment is relevant, so this rule does not try: under comments: forbid every comment is a finding unless it is recognizably not prose. It reads the # comments of analyzed production modules and test modules. Consecutive comment lines on lines of their own are one finding; a trailing comment is its own. Not reported: a comment that starts with a tool directive in that tool's own syntax, such as noqa: E501, type: ignore[attr-defined], pyright: ignore, pylint: disable=..., mypy: ignore-errors, pragma: no cover, fmt: off, isort: skip, nosec or smelt: ignore[...]. Text after a suppression is its reason, which meta/missing-tool-suppression-reason and meta/missing-suppression-reason govern. Any other text beside a directive is reported: text before it, text after a directive that suppresses nothing, such as fmt: skip, and a prefix without the directive's syntax, such as a type comment other than type: ignore. Also not reported: a shebang or an encoding declaration on the first two lines, and a license header before the first statement whose first line starts with Copyright, (c), SPDX- or Licensed under. Links and issue references get no exception, because a link lets any prose pass beside it: the reason for a workaround belongs in the commit message, open work in an issue. Docstrings and other strings are not comments here. An inline suppression does not hide a finding of this rule, because it would be a comment excusing the code; exceptions are scoped ignore entries in smelt.yml. allow exempts a more specific package.

## Bad

```python
# The SDK drops the first request after a reconnect, so try twice.
for _ in range(2):  # https://github.com/org/sdk/issues/412
    response = client.fetch()

TIMEOUT = 5  # seconds
```

## Good

```python
for _ in range(FETCH_ATTEMPTS_AFTER_RECONNECT):
    response = client.fetch()

TIMEOUT_SECONDS = 5
```

## How to fix

Say in code what the comment says: rename or extract so a name states what the code does, give a value a name or type that carries its meaning, and pin the reason for a special case in a test named after it. Record an exception to another rule as a scoped ignore entry in smelt.yml, open work as an issue, and why the code changed, with any upstream link, in the commit message. Keep a tool directive alone. No source is rewritten. Set style.comments: forbid, or the option in a package override, to enable the rule.

## Config

- `style.comments`
- `overrides`

Explain it in the terminal with `smelt explain layout/forbidden-comment`.
