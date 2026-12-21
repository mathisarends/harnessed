from collections.abc import Iterable

from harnessed.models import ToolDefinition

SKILL_TOOLS = frozenset({"load_skill", "read_skill_file"})


def own_tools(definitions: Iterable[ToolDefinition]) -> tuple[ToolDefinition, ...]:
    return tuple(definition for definition in definitions if definition.name not in SKILL_TOOLS)
