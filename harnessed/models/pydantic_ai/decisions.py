"""Translation for models that answer typed questions and write no text."""

from __future__ import annotations

from typing import TYPE_CHECKING

from harnessed.errors import ConfigError, HandOffError
from harnessed.models.messages import Message, Role
from harnessed.models.model import ModelRequest, OutputSchema

if TYPE_CHECKING:
    from pydantic_ai.models import Model as NativeModel
    from pydantic_ai.models import ModelRequestParameters


def writes_text(model: NativeModel) -> bool:
    """Whether the model can answer in text; a decision model only answers typed questions."""
    return bool(model.profile.get("supports_text_output", True))


def opening_instructions(request: ModelRequest) -> tuple[Message, ...]:
    """The system messages that open a request, which hold the session's system prompt."""
    opening: list[Message] = []
    for message in request.messages:
        if message.role != Role.SYSTEM:
            break
        opening.append(message)
    return tuple(opening)


def output_purpose(schema: OutputSchema) -> str | None:
    """What the output type says it is for: its docstring, kept as the schema description."""
    description = schema.json_schema.get("description")
    if isinstance(description, str) and description:
        return description
    return None


def ask_without_text(parameters: ModelRequestParameters, request: ModelRequest) -> None:
    """Complete the parameters of a model that answers questions instead of writing text."""
    from pydantic_ai import InstructionPart

    if request.output_schema is None:
        raise ConfigError(
            "This model writes no text, so its step needs an output type: run the turn "
            "with output=..., and leave summary steps and compaction to a text model"
        )
    parameters.allow_text_output = False
    instructions = opening_instructions(request)
    # An empty list would tell PydanticAI that the caller supplied no instructions.
    if instructions:
        parameters.instruction_parts = [InstructionPart(message.text) for message in instructions]


def hand_off(error: Exception) -> HandOffError | None:
    """Translate a step that a decision model left to another model."""
    from pydantic_ai.models.decision import DecisionHandOff, UnsureRoute

    if not isinstance(error, DecisionHandOff):
        return None
    picked = f"{error.model_name} picked {error.route!r} (probability {error.probability:.2f})"
    if isinstance(error, UnsureRoute):
        reason = f"below the route threshold {error.threshold:.2f}"
    else:
        reason = "and cannot fill its arguments"
    return HandOffError(
        f"Model handed the step off: {picked} {reason}",
        route=error.route,
        probability=error.probability,
    )
