# architecture/eager-optional-import

Loading an entry module eagerly imports an optional dependency.

- **Category:** architecture
- **Activation:** policy — Enabled when architecture.optional_imports declares entry modules and optional imports.
- **Severity when active:** error
- **Automatic fix:** none; repair by hand
- **Guide:** Keep optional dependencies out of the startup imports of protected entry points
- **Smell:** A core entry module needs an extra even before the optional operation runs.
- **No smell:** If the dependency is mandatory, update the packaging metadata and the entry point policy together.
- **Fix:** Defer the import and smoke-test the entry point without the extra installed.

## Why

An optional SDK can break basic imports or CLI help even behind a permitted adapter. Declare exact local entry modules and explicit Python import roots per extra. The shortest explicit path follows unconditional module and class imports, including re-exports and direct literal loader calls. It excludes typing guards, other conditionals, fallback handling and function bodies. Implicit package initialization, calls into functions and unresolved loaders can still load dependencies. Verify a minimal installation separately.

## Bad

```python
# app/audio.py, re-exported by app
import sounddevice

def play(data):
    sounddevice.play(data)
```

## Good

```python
# app/audio.py
def play(data):
    import sounddevice
    sounddevice.play(data)
```

## How to fix

Load the SDK inside the optional operation or move the eager re-export out of the protected entry point.

## Config

- `architecture.optional_imports`
- `architecture.optional_import_entries`

Explain it in the terminal with `smelt explain architecture/eager-optional-import`.
