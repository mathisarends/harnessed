from smelt.rules import forbid, imports

forbid(
    "project/stdlib-kernel",
    imports.from_package("harnessed.kernel").to_package("pydantic"),
    hint="Use a dataclass. The kernel imports the standard library only.",
)

forbid(
    "project/stdlib-tracing",
    imports.from_package("harnessed.tracing").to_package("pydantic"),
    hint="Use a dataclass. Tracing imports the standard library only.",
)
