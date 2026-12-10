"""Translation of a request's tool requirement into PydanticAI's tool choice."""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import TYPE_CHECKING

from harnessed.errors import InvalidRequest
from harnessed.models.model import ModelRequest, ToolRequirement, ToolRequirementMode

from .conversion import provider_error

if TYPE_CHECKING:
    from pydantic_ai import ToolChoice

logger = logging.getLogger(__name__)


def tool_choice(requirement: ToolRequirement) -> ToolChoice:
    """PydanticAI's tool choice for a requirement; None leaves the choice to the model.

    PydanticAI keeps the tool list and sends the choice as the provider's
    ``tool_choice`` wherever the provider can force one tool, so the tool
    definitions stay in the cached prompt prefix.
    """
    match requirement.mode:
        case ToolRequirementMode.ANY:
            return "required"
        case ToolRequirementMode.NONE:
            return "none"
        case ToolRequirementMode.TOOL if requirement.name is not None:
            return [requirement.name]
        case _:
            return None


def without_requirement(request: ModelRequest, error: Exception) -> ModelRequest | None:
    """The request to resend after a refused tool requirement, or None to raise the error.

    PydanticAI refuses a forced call before sending it when the model profile
    says it cannot force one, at all or not while thinking. A provider that
    PydanticAI does not know to refuse it rejects the request instead. Both
    reject the request before generating anything, so resending it costs
    nothing. The resent request leaves the choice to the model; a ToolPolicy
    hook remains the place that enforces an order.
    """
    from pydantic_ai import UserError

    requirement = request.tool_requirement
    refused = isinstance(error, UserError) or isinstance(provider_error(error), InvalidRequest)
    if requirement.mode is ToolRequirementMode.AUTO or not refused:
        return None
    logger.warning(
        "Sending the request again without the tool requirement '%s' after: %s",
        requirement.mode,
        error,
    )
    return replace(request, tool_requirement=ToolRequirement.auto())
