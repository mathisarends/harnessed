from collections.abc import Iterable

from harnessed.models import ToolDefinition

# Agent lists SkillTools, whose tools every session offers even without skills.
SKILL_TOOLS = frozenset({"load_skill", "read_skill_file"})


def own_tools(definitions: Iterable[ToolDefinition]) -> tuple[ToolDefinition, ...]:
    """The definitions a test registered, without the skill tools every Agent offers."""
    return tuple(definition for definition in definitions if definition.name not in SKILL_TOOLS)
