# Releases and compatibility

Harnessed supports Python 3.12 through 3.15 on Linux, Windows and macOS.
The SDK requires Pydantic. Provider integrations are optional extras.

## Compatibility policy

Harnessed is alpha software. Minor releases in the 0.x series may change
public APIs and storage formats. Patch releases aim to preserve compatibility.
Pin the package version for reproducible deployments.

Features in `harnessed.experimental` can change in any release, including
the session values they store. Applications own the schemas for their
[custom events](guides/events.md#declare-application-events) and
[structured outputs](guides/structured-output.md).

See [stored documents](guides/sessions.md#stored-documents) for how sessions are
read and written, the [changelog](../CHANGELOG.md) for release notes and
[GitHub releases](https://github.com/mathisarends/harnessed/releases) for
published distributions.
