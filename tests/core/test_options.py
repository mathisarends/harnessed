import pytest
from pydantic import TypeAdapter, ValidationError

from harnessed.context import ContextBudget
from harnessed.kernel import Scope
from harnessed.models import GenerationSettings, ModelInfo, ModelRequest, ModelUsage
from harnessed.runtime.options import ReActLoopConfig
from harnessed.tools import ToolRegistry


@pytest.mark.parametrize("rule", ["publish", "", lambda: None])
def test_approval_selectors_are_typed(rule):
    from harnessed import ApprovalRules, Approvals

    with pytest.raises(TypeError):
        Approvals(rules=ApprovalRules(ask=[rule]))


@pytest.mark.parametrize(
    "options",
    [
        pytest.param({"max_steps": True}, id="boolean-max-steps"),
        pytest.param({"max_steps": "2"}, id="text-max-steps"),
        pytest.param({"max_tokens": 0}, id="zero-max-tokens"),
        pytest.param({"context_window": -1}, id="negative-context-window"),
        pytest.param({"max_parallel_tools": 0}, id="zero-parallel-tools"),
        pytest.param({"tool_timeout_seconds": float("inf")}, id="infinite-tool-timeout"),
        pytest.param({"on_max_tokens": "guess"}, id="unknown-max-tokens-policy"),
    ],
)
def test_loop_options_are_strict_and_declarative(options):
    with pytest.raises(ValidationError):
        ReActLoopConfig(**options)


@pytest.mark.parametrize(
    "options",
    [
        pytest.param({"limit": 0}, id="zero-limit"),
        pytest.param({"reserve_tokens": -1}, id="negative-reserve"),
        pytest.param({"limit": True}, id="boolean-limit"),
    ],
)
def test_context_budget_options_are_strict(options):
    with pytest.raises(ValidationError):
        ContextBudget(**options)


@pytest.mark.parametrize("timeout", [0, -1, True, "1", float("nan"), float("inf")])
def test_tool_timeouts_reject_invalid_values_at_both_configuration_boundaries(timeout):
    with pytest.raises(ValidationError):
        ReActLoopConfig(tool_timeout_seconds=timeout)
    registry = ToolRegistry(Scope())
    with pytest.raises(ValidationError):
        registry.register(lambda: None, timeout_seconds=timeout)


def test_neutral_model_metadata_and_request_constraints_are_schema_visible():
    assert (
        TypeAdapter(GenerationSettings).json_schema()["properties"]["max_tokens"]["anyOf"][0][
            "minimum"
        ]
        == 1
    )
    for construct in (
        lambda: ModelInfo(""),
        lambda: ModelInfo("model", context_window=0),
        lambda: ModelInfo("model", supports_images="yes"),
        lambda: ModelRequest((), settings=GenerationSettings(max_tokens=True)),
        lambda: ModelUsage(-1),
        lambda: ModelUsage(1, cost=float("nan")),
    ):
        with pytest.raises(ValidationError):
            construct()
