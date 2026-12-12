# Releases and compatibility

Harnessed 0.x is alpha software. The [changelog](../CHANGELOG.md) records the
version history and upgrade instructions. Published artifacts are listed in
[GitHub releases](https://github.com/mathisarends/harnessed/releases).

## 0.37.0 (Unreleased)

Plugins can expose typed events and packaged skills. Applications can inspect
live sessions, review approvals with a model and continue a child conversation.
The [upgrade guide from 0.36.0](../CHANGELOG.md#upgrade-from-0360) covers
breaking changes to event imports, workspaces, tool output and child receipts.
Existing sessions reopen directly. Upgrade session and audit readers before
writers and expect fresh authorization for previously remembered actions.

## 0.36.0 (2026-12-11)

Plugins can queue turns in the session that activated them. Request hooks can
ask a provider to require a tool call, and policy hooks can explain a denial
to the model. Existing sessions open directly. Upgrade session and audit readers
before writers. See the [upgrade guide from 0.35.0](../CHANGELOG.md#upgrade-from-0350).

## 0.35.0 (2026-12-08)

Decision models can select tools with closed parameter choices and return
structured answers. Usage records can name the model, and the optional pricing
integration can fill in missing costs. Plugin instructions and tool conditions
have new declarations. Upgrade session and audit readers before writers. See the
[upgrade guide from 0.34.1](../CHANGELOG.md#upgrade-from-0341).

## 0.34.1 (2026-12-05)

Expected tool rejections log at `INFO` and timeouts at `WARNING` without
tracebacks. Unexpected tool exceptions still log at `ERROR` with a traceback.

## 0.34.0 (2026-12-05)

`ReActLoop` replaces `AgentLoop` and makes step limits opt-in through
`StepLimit`. Assistant messages preserve progress and answer parts, and
plugins declare tool configuration on their tool methods. Existing sessions
open directly. Upgrade readers before writers for multipart assistant content.
See the [upgrade guide from 0.33.0](../CHANGELOG.md#upgrade-from-0330).

## 0.33.0 (2026-12-04)

[Host binding](reference/sdk.md#host) lets an application share plugin resources
across isolated sessions. Existing sessions open directly. See the
[upgrade guide from 0.32.1](../CHANGELOG.md#upgrade-from-0321).

## 0.32.1 (2026-12-03)

Harnessed 0.32.1 adds support for Python 3.15 on Linux, Windows and macOS.

## 0.32.0 (2026-12-02)

[Tool search](guides/tool-search.md) lets models discover deferred tool schemas
on demand. Existing sessions open directly. For mixed-version deployments,
upgrade readers before writers. See the
[upgrade guide from 0.31.0](../CHANGELOG.md#upgrade-from-0310).

## Compatibility policy

- Minor releases during 0.x may introduce breaking API or storage changes. Release
  notes identify these changes and any required upgrade steps.
- Patch releases within a minor line are intended for compatible fixes. Pin the
  exact package version for reproducible deployments and persisted workflows.
- Names imported from `harnessed.experimental` are outside this policy. They and
  the session values they store may change or be removed in any release, including
  a patch release. The changelog records each such change.
- Current conversation state uses format **6**, full recovery documents use
  format **9**, snapshots use format **3**, journal entries use format **4**,
  and standalone audit-event envelopes use version **12**. The
  [session guide](guides/sessions.md#read-compatibility-and-offline-migration)
  lists the readable versions and explains how to migrate older documents.
- Back up application-owned state and older archives before upgrading.
  Application-defined events and versioned output contracts have their own
  validation requirements; see
  [custom events](guides/events.md) and
  [structured answers](guides/structured-output.md).

Harnessed supports Python 3.12 through 3.15 on Linux, Windows and macOS.
Importing any Harnessed subpackage initializes the SDK and loads Pydantic.
Provider integrations are optional extras. Harnessed is distributed under the
[MIT License](https://github.com/mathisarends/harnessed/blob/main/LICENSE).
