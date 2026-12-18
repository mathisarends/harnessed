# meta/unused-suppression

An inline suppression or YAML ignore entry hides nothing, or a suppression names an unknown identifier.

- **Category:** meta
- **Activation:** default — Enabled by default.
- **Severity when active:** warning
- **Automatic fix:** some findings carry a fix
- **Guide:** Remove suppressions that no longer match a finding

## Why

Stale suppressions hide future violations on the same line and make readers believe there is an exception where there is none. Inline exceptions require one full rule name and a reason. File exceptions belong in a reasoned YAML ignore entry. After a complete check, an ignore entry that hid no finding is reported too, such as one whose paths match no file; limited runs and runs that skip the entry's rules do not judge entries.

## Bad

```python
import os  # smelt: ignore[architecture/forbidden-layer-dependency] -- legacy
```

## Good

```python
import os
```

## How to fix

Remove an unused comment or ignore entry. When the finding names the line it missed, move the directive there, or put `# smelt: ignore-next[<rule>] -- <reason>` on its own line directly above the statement. Check the intended scope before renaming a retired selector. An invalid directive never hides a finding.

## Config

- `rules`
- `ignore`

Explain it in the terminal with `smelt explain meta/unused-suppression`.
