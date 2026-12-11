import io
import os
from collections.abc import Iterator
from importlib.resources.abc import Traversable
from pathlib import Path, PureWindowsPath
from typing import ClassVar, override
from unicodedata import normalize

from harnessed.errors import ConfigError

from .values import SkillInfo


def read_skill(root: Traversable, *, body: bool = False) -> tuple[SkillInfo, str | None]:
    path = root / "SKILL.md"
    try:
        path = _resource(root, "SKILL.md")
        with _open_text(path) as stream:
            if stream.readline().lstrip("\ufeff").strip() != "---":
                raise ValueError("SKILL.md must begin with YAML frontmatter")
            header = []
            for line in stream:
                if line.rstrip("\r\n \t") == "---":
                    break
                header.append(line)
            else:
                raise ValueError("Skill frontmatter has no closing --- delimiter")
            data = _metadata("".join(header))
            name, description = data.pop("name", None), data.pop("description", None)
            compatibility = data.get("compatibility")
            if "compatibility" in data and (
                not isinstance(compatibility, str) or not 1 <= len(compatibility) <= 500
            ):
                raise ValueError("compatibility must contain 1-500 characters")
            metadata = data.get("metadata")
            if "metadata" in data and (
                not isinstance(metadata, dict)
                or any(
                    not isinstance(k, str) or not isinstance(v, str) for k, v in metadata.items()
                )
            ):
                raise ValueError("metadata must map string keys to string values")
            for field in ("license", "allowed-tools"):
                if field in data and not isinstance(data[field], str):
                    raise ValueError(f"{field} must be a string")
            info = SkillInfo(name=name, description=description, metadata=data)
            if info.name != normalize("NFKC", root.name):
                raise ValueError("Skill name must match its directory name")
            return info, stream.read() if body else None
    except Exception as error:
        if isinstance(error, ConfigError):
            raise
        raise ConfigError(f"Invalid skill at {path}: {error}") from error


def skill_root(source: Traversable) -> Traversable:
    """Locate a source directory; a filesystem path resolves to its real location."""
    try:
        root = source.expanduser().resolve(strict=True) if isinstance(source, Path) else source
        if not root.is_dir():
            raise ValueError("Source is not a directory")
        return root
    except (OSError, ValueError, RuntimeError) as error:
        raise ConfigError(f"Invalid skill source {source}: {error}") from error


def skill_directories(root: Traversable) -> list[Traversable]:
    """The direct child directories of a located folder that declare a skill."""
    if not isinstance(root, Path):
        children = sorted(root.iterdir(), key=lambda child: child.name)
        return [child for child in children if (child / "SKILL.md").is_file()]
    directories: list[Traversable] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir():
            continue
        resolved = child.resolve()
        if not resolved.is_relative_to(root):
            raise ConfigError(f"Skill source escapes its configured directory: {child}")
        declaration = child / "SKILL.md"
        if declaration.exists() or declaration.is_symlink():
            directories.append(resolved)
    return directories


def skill_files(root: Traversable) -> list[str]:
    """Every resource of a skill as a path relative to its directory."""
    if not isinstance(root, Path):
        return sorted(_packaged_files(root, ""))
    result = []
    for directory, children, names in os.walk(root, followlinks=False):
        children[:] = [
            name
            for name in children
            if not (path := Path(directory) / name).is_symlink() and not path.is_junction()
        ]
        for name in sorted(names):
            relative = (Path(directory) / name).relative_to(root).as_posix()
            try:
                _resource(root, relative)
            except (OSError, ValueError):
                continue
            result.append(relative)
    return sorted(result)


def read_resource(root: Traversable, path: str) -> str:
    with _open_text(_resource(root, path)) as stream:
        return stream.read()


def require_yaml():
    try:
        import yaml
    except ImportError as error:
        raise ConfigError("Install skill folder support: uv add 'harnessed[skills]'") from error
    return yaml


def _metadata(text: str) -> dict:
    yaml = require_yaml()

    class UniqueLoader(yaml.SafeLoader):
        # Skill frontmatter scalars are strings, including names such as `on` and `123`.
        # Keep this local so ordinary SafeLoader users retain their YAML type resolution.
        yaml_implicit_resolvers: ClassVar[dict[str, list[object]]] = {}

        @override
        def construct_mapping(self, node, deep=False):
            self.flatten_mapping(node)
            result = {}
            for key, value in node.value:
                name = self.construct_object(key, deep=deep)
                if name in result:
                    raise ValueError(f"Duplicate frontmatter key: {name}")
                result[name] = self.construct_object(value, deep=deep)
            return result

    value = yaml.load(text, Loader=UniqueLoader)
    if not isinstance(value, dict):
        raise ValueError("Skill frontmatter must be a mapping")
    return value


def _resource(root: Traversable, relative: str) -> Traversable:
    """The regular file a relative path names inside a skill's directory."""
    parts = _relative_parts(relative)
    if isinstance(root, Path):
        return _inside(root, parts)
    resource = root.joinpath(*parts)
    if not resource.is_file():
        raise ValueError("Skill file paths must name regular files inside their skill directory")
    return resource


def _relative_parts(relative: str) -> tuple[str, ...]:
    windows = PureWindowsPath(relative)
    parts = tuple(part for part in relative.replace("\\", "/").split("/") if part not in {"", "."})
    if not parts or ".." in parts or Path(relative).is_absolute() or windows.drive or windows.root:
        raise ValueError("Skill file paths must stay inside their skill directory")
    return parts


def _inside(root: Path, parts: tuple[str, ...]) -> Path:
    # A symlink or a moved directory must not lead a read outside the skill.
    if root.resolve() != root:
        raise ValueError("The skill directory changed its resolved location")
    path = root.joinpath(*parts).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError("Skill file paths must name regular files inside their skill directory")
    return path


def _packaged_files(directory: Traversable, prefix: str) -> Iterator[str]:
    for child in directory.iterdir():
        relative = f"{prefix}{child.name}"
        if child.is_dir():
            yield from _packaged_files(child, f"{relative}/")
        elif child.is_file():
            yield relative


def _open_text(resource: Traversable) -> io.TextIOWrapper:
    # Both readers keep line endings, so frontmatter and bodies read the same everywhere.
    if isinstance(resource, Path):
        return resource.open(encoding="utf-8", newline="")
    # Traversable.open() takes no newline option.
    return io.TextIOWrapper(resource.open("rb"), encoding="utf-8", newline="")
