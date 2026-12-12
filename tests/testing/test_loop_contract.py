import pytest

from harnessed import ActiveTurn, Loop, ReActLoop
from harnessed.testing.contracts import LoopContract


class TestReActLoop(LoopContract):
    def create_loop(self) -> ReActLoop:
        return ReActLoop()


class _OneStep(Loop):
    async def run_turn(self, turn: ActiveTurn) -> None:
        await turn.start()
        if not turn.ended and (turn.steps or await turn.step() is not None):
            await turn.end()


class TestOneStep(LoopContract):
    def create_loop(self) -> _OneStep:
        return _OneStep()


class _LeavesTurnOpen(Loop):
    async def run_turn(self, turn: ActiveTurn) -> None:
        await turn.start()


class _EndsTwice(Loop):
    async def run_turn(self, turn: ActiveTurn) -> None:
        await turn.start()
        await turn.step()
        await turn.end()


class _BrokenContract(LoopContract):
    def __init__(self, recipe: type[Loop]) -> None:
        self.recipe = recipe

    def create_loop(self) -> Loop:
        return self.recipe()


async def test_contract_surfaces_a_loop_returning_with_an_open_turn() -> None:
    contract = _BrokenContract(_LeavesTurnOpen)
    with pytest.raises(RuntimeError, match=r"_LeavesTurnOpen.run_turn\(\) returned without ending"):
        await contract.test_independent_turns()


async def test_contract_reports_early_failure_while_waiting_for_a_model() -> None:
    contract = _BrokenContract(_LeavesTurnOpen)
    with pytest.raises(RuntimeError, match=r"_LeavesTurnOpen.run_turn\(\) returned without ending"):
        await contract.test_cancel_active_request()


async def test_contract_surfaces_a_second_end_after_policy_rejection() -> None:
    contract = _BrokenContract(_EndsTwice)
    with pytest.raises(ValueError, match=r"Turn\.EndedEvent must close the current turn"):
        await contract.test_rejected_step_ends_turn_once()
