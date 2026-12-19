# docs/excess-document-words

A document exceeds the word budget set for its path.

- **Category:** docs
- **Activation:** policy — Enabled when docs.budgets sets at least one file glob and word limit.
- **Severity when active:** error
- **Automatic fix:** none; repair by hand
- **Guide:** Keep each document within the word budget for its path
- **Smell:** A short guide has grown past its configured limit.
- **No smell:** Documents with no matching budget or at the limit pass.
- **Fix:** Cut repeated text or link to a focused reference.

## Why

A short entry point lets readers find the guidance they need. Set a limit for each kind of document in docs.budgets. Paths are relative to the project root. * matches within a path segment and **/ matches zero or more directories. The lowest matching limit applies once per file. Smelt counts whitespace-separated words in the file itself, including examples and front matter. It does not follow links or @imports. Use docs/excess-instruction-words to budget imported instructions separately. Changed checks and debt track each started block of 50 excess words.

## Bad

```yaml
docs:
  budgets:
    "**/SKILL.md": 500
# smelt/skills/smelt/SKILL.md contains 1,643 words.
```

## Good

```yaml
docs:
  budgets:
    "**/SKILL.md": 500
# The skill has 348 words and links to the rule catalog.
```

## How to fix

Remove repeated guidance and move detailed examples into a linked reference. Keep decisions specific to the project.

## Config

- `docs.budgets`
- `project.exclude`
- `ignore`

Explain it in the terminal with `smelt explain docs/excess-document-words`.
