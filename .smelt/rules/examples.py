from smelt.rules import forbid, modules

forbid(
    "project/no-examples",
    modules.containing_words("example", "examples"),
    hint="Show usage in a guide under docs/guides and test the behavior.",
)
