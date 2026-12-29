from smelt.rules import imports, require

require(
    "project/react-loop-contract",
    imports.from_package("harnessed.runtime.react_loop")
    .to_package("harnessed.runtime")
    .through("loop", "options"),
    hint="Add what the loop needs to ActiveTurn in harnessed.runtime.loop.",
)
