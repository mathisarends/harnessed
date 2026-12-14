# layout/module-name-convention

A module or package violates a declared naming convention.

- **Category:** layout
- **Activation:** policy — Enabled when style.forbidden_names lists names or a policy forbids private modules.
- **Severity when active:** error
- **Automatic fix:** none; repair by hand
- **Guide:** Follow the module and package naming policy

## Why

Generic names such as utils hide responsibility. A separate private_modules policy can also forbid leading underscores on modules and packages. Each restriction applies only where declared. Python entry points keep their reserved names. Private functions and attributes are unaffected.

## Bad

```text
app/utils.py
app/_service.py
```

## Good

```text
app/durations.py
app/service.py
```

## How to fix

Choose a descriptive permitted module name and update imports and exports. No files are renamed automatically.

## Config

- `style.forbidden_names`
- `style.private_modules`
- `overrides`

Explain it in the terminal with `smelt explain layout/module-name-convention`.
