# docs/excess-instruction-words

An agent instruction file loads more words at session start than the budget allows.

- **Category:** docs
- **Activation:** policy — Enabled when the docs/excess-instruction-words entry sets max, including zero.
- **Severity when active:** error
- **Automatic fix:** none; repair by hand
- **Guide:** Keep agent instruction files within the word budget
- **Smell:** Instructions a check already enforces dilute the ones that need judgment.
- **No smell:** Instructions that all need judgment justify a higher max; exclude a generated instruction file with a reasoned project.exclude entry.
- **Fix:** Delete restated policy and history until the file fits the budget.

## Why

Agents load these files into every session and rarely delete from them, so each line costs context and competes with the task. Every AGENTS.md and CLAUDE.md below the project root is measured on its own, together with the Markdown files it imports with @path, up to four levels deep. Imports in code spans and code blocks do not count. Debt and changed checks accept the current size of a file over the budget and report it again for every 50 words it gains.

## Bad

```text
# rules: {docs/excess-instruction-words: {max: 500}}
# AGENTS.md: 2,268 words that restate the policy and the history of past changes
```

## Good

```text
# AGENTS.md: 300 words that point to `smelt context --guide` and keep the instructions that need judgment
```

## How to fix

Delete what a check, the code or smelt context already says, and descriptions of past changes. Turn a correction you repeat into a check. Move instructions for one part of the project into an instruction file in that directory.

## Config

- `rules`
- `project.exclude`
- `ignore`

Explain it in the terminal with `smelt explain docs/excess-instruction-words`.
