from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from harnessed.models import Decision
from harnessed.models.messages import RiskLevel, UserAuthorization


class ReviewAssessment(BaseModel):
    """The review model's assessment of one exact action and its side effects."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    risk: RiskLevel
    authorization: UserAuthorization
    reason: Annotated[str, Field(min_length=1, max_length=512)]

    def default_decision(self) -> Decision:
        """Allow scoped routine work and explicitly authorized, bounded changes."""
        if self.risk is RiskLevel.CRITICAL or self.authorization is UserAuthorization.DENIED:
            return Decision.DENY
        if self.risk is RiskLevel.LOW and self.authorization is UserAuthorization.IMPLIED:
            return Decision.ALLOW
        if self.risk in (RiskLevel.LOW, RiskLevel.MEDIUM) and (
            self.authorization is UserAuthorization.EXPLICIT
        ):
            return Decision.ALLOW
        return Decision.ASK
