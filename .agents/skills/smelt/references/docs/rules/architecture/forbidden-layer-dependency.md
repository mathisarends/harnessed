# architecture/forbidden-layer-dependency

A layer imports a forbidden internal or third-party dependency.

- **Category:** architecture
- **Activation:** policy — Enabled when architecture.layers defines layer dependencies.
- **Severity when active:** error
- **Automatic fix:** none; repair by hand
- **Guide:** Import only from layers this layer may depend on; reach other layers through a port wired in the composition root

## Why

Layers only stay replaceable and testable when dependencies point in one direction. An application service that imports infrastructure cannot be used without the database, HTTP client or framework behind it. With architecture.import_graph.transitive, the allowlist also applies to every reachable layer, including paths through allowed layers and helpers. Indirect findings include a shortest import chain. External packages are checked only against an explicit third_party policy. An internal allowlist alone never prohibits third-party imports.

## Bad

```python
# voice/application/session.py
from gateway.features.voice.infra.sql import SqlVoiceSessionRepository
```

## Good

```python
# voice/application/session.py
from gateway.features.voice.application.ports import VoiceSessionRepository

# gateway/bootstrap.py wires SqlVoiceSessionRepository to the port
```

## How to fix

Depend on an abstraction (a port) owned by the importing layer or an allowed layer, and wire the concrete implementation in the composition root.

## Config

- `architecture.layers.<layer>.may_depend_on`
- `architecture.layers.<layer>.modules`
- `architecture.import_graph.transitive`
- `architecture.import_graph.type_checking`

Explain it in the terminal with `smelt explain architecture/forbidden-layer-dependency`.
