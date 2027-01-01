from smelt.architecture import imports, require

require(
    "react-loop-contract",
    imports.from_package("harnessed.runtime.react_loop")
    .to_package("harnessed.runtime")
    .through("loop", "options"),
    hint="Add what the loop needs to ActiveTurn in harnessed.runtime.loop.",
)
