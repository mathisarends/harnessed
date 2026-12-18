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
