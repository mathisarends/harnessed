from typing import assert_type

from harnessed import ActiveTurn, Loop, Session
from harnessed.sessions import ApprovalGrant, ParentLink, PendingApproval, TurnStart


def inspect(session: Session) -> None:
    assert_type(session.parent, ParentLink | None)
    assert_type(session.approvals.pending, tuple[PendingApproval, ...])
    assert_type(session.approvals.grants, tuple[ApprovalGrant, ...])
    assert_type(session.approvals.grant_for("deploy", scope="tool-policy"), ApprovalGrant | None)
    for turn in session.turns:
        assert_type(turn.start, TurnStart)
        assert_type(turn.start.output_type, str | None)


class Recorded(Loop):
    async def run_turn(self, turn: ActiveTurn) -> None:
        start = await turn.start()
        assert_type(start, TurnStart)
        assert_type(start.limits.max_steps, int | None)
        await turn.end()
