from importlib.resources.abc import Traversable
from os import PathLike
from pathlib import Path
from typing import override

from harnessed.errors import ConfigError
from harnessed.runtime.plugin import Plugin
from harnessed.skills import Skill, SkillCollection, SkillDirectory, SkillSource
from harnessed.skills.files import require_yaml


class Skills(Plugin):
    """Contribute an application's own skills; plugins bring theirs through ``skills()``.

    A location given as it is names a folder of skills, like ``Skill.scan()``.
    Relative filesystem paths resolve from the working directory in which the
    agent is built.
    """

    def __init__(self, *sources: str | PathLike[str] | Traversable | SkillSource) -> None:
        super().__init__()
        self.sources = _sources(sources)

    @override
    def skills(self) -> list[SkillSource]:
        return [_anchored(source) for source in self.sources]


def _sources(
    sources: tuple[str | PathLike[str] | Traversable | SkillSource, ...],
) -> tuple[SkillSource, ...]:
    selected = tuple(_source(source) for source in sources)
    if any(not isinstance(source, Skill) for source in selected):
        require_yaml()
    return selected


def _source(source: str | PathLike[str] | Traversable | SkillSource) -> SkillSource:
    match source:
        case Skill() | SkillDirectory() | SkillCollection():
            return source
        case str() | PathLike() | Traversable():
            return Skill.scan(source)
        case _:
            raise ConfigError(
                "Skill sources must be folders, Skill.from_dir(...), Skill.scan(...) "
                "or inline Skill values"
            )


def _anchored(source: SkillSource) -> SkillSource:
    """Anchor an application's relative folders at its working directory."""
    match source:
        case Skill():
            return source
        case SkillDirectory(root):
            return SkillDirectory(_absolute(root))
        case SkillCollection(root):
            return SkillCollection(_absolute(root))


def _absolute(root: Traversable) -> Traversable:
    if not isinstance(root, Path):
        return root
    try:
        return root.expanduser().absolute()
    except RuntimeError as error:
        raise ConfigError(f"Invalid skill source {root}: {error}") from error
