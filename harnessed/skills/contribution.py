from collections.abc import Iterable
from dataclasses import dataclass
from importlib.resources.abc import Traversable
from pathlib import Path

from harnessed.errors import ConfigError, PluginConflict
from harnessed.kernel import run_sync

from .files import read_skill, require_yaml, skill_directories, skill_root
from .values import Skill, SkillCollection, SkillDirectory, SkillEntry, SkillSource


@dataclass(frozen=True, slots=True, eq=False)
class SkillContribution:
    """The skill sources one plugin recipe brings into a session."""

    recipe: object
    plugin: str
    sources: tuple[SkillSource, ...]

    def __post_init__(self) -> None:
        for source in self.sources:
            self._check(source)

    def __str__(self) -> str:
        labels = [_label(source) for source in self.sources]
        return f"{self.plugin}: {'; '.join(labels)}"

    async def discover(self) -> tuple[SkillEntry, ...]:
        """Read the declared skills' metadata; earlier sources win within the plugin."""
        try:
            entries = await run_sync(self._read)
        except ConfigError:
            raise
        except (OSError, ValueError, RuntimeError) as error:
            raise ConfigError(f"Cannot read the skills of {self}: {error}") from error
        return tuple(entries.values())

    def _check(self, source: object) -> None:
        match source:
            case Skill():
                return
            case SkillDirectory(root) | SkillCollection(root):
                # A relative path would depend on the application's working directory.
                if isinstance(root, Path) and not root.is_absolute():
                    raise ConfigError(
                        f"{self.plugin}.skills() paths must be absolute, for example "
                        f"importlib.resources.files(__package__) / 'skills'; got {root}"
                    )
                require_yaml()
            case _:
                raise ConfigError(
                    f"{self.plugin}.skills() must contain Skill values, "
                    f"Skill.from_dir(...) or Skill.scan(...); got {source!r}"
                )

    def _read(self) -> dict[str, SkillEntry]:
        entries: dict[str, SkillEntry] = {}
        for source in self.sources:
            for entry in _source_entries(source, self.plugin):
                name = entry.info.name
                prior = entries.get(name)
                entries[name] = entry if prior is None else _shadowed(prior, entry)
        return entries


def check_unique(entries: Iterable[SkillEntry]) -> None:
    """Reject skills that share a name; nothing is replaced implicitly between plugins."""
    claimed: dict[str, str] = {}
    for entry in entries:
        name = entry.info.name
        if name in claimed:
            raise PluginConflict(
                f"Skill {name!r} is contributed by both {claimed[name]} and {entry.plugin}"
            )
        claimed[name] = entry.plugin


def _label(source: SkillSource) -> str:
    match source:
        case Skill():
            return source.name
        case SkillDirectory(root) | SkillCollection(root):
            return str(root)


def _shadowed(prior: SkillEntry, later: SkillEntry) -> SkillEntry:
    origin = _label(later.source) if isinstance(later.source, SkillDirectory) else "inline"
    return SkillEntry(prior.info, prior.plugin, prior.source, shadows=(*prior.shadows, origin))


def _source_entries(source: SkillSource, plugin: str) -> list[SkillEntry]:
    match source:
        case Skill():
            return [SkillEntry(source, plugin, source)]
        case SkillDirectory(root):
            return [_directory_entry(skill_root(root), plugin)]
        case SkillCollection(root):
            directories = skill_directories(skill_root(root))
            return [_directory_entry(directory, plugin) for directory in directories]


def _directory_entry(root: Traversable, plugin: str) -> SkillEntry:
    info, _ = read_skill(root)
    return SkillEntry(info, plugin, SkillDirectory(root))
