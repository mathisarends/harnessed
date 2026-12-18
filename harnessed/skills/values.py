from collections.abc import Mapping
from dataclasses import dataclass
from importlib.resources.abc import Traversable
from os import PathLike
from pathlib import Path
from typing import Annotated, Any, Protocol
from unicodedata import normalize

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_serializer,
    model_validator,
)

from harnessed.models.values import freeze, to_dict


def _skill_name(value: str) -> str:
    name = normalize("NFKC", value.strip())
    if (
        not 1 <= len(name) <= 64
        or name != name.lower()
        or name.startswith("-")
        or name.endswith("-")
        or "--" in name
        or not all(character.isalnum() or character == "-" for character in name)
    ):
        raise ValueError(
            "Skill names must contain 1-64 lowercase alphanumeric characters with single "
            "hyphens between groups"
        )
    return name


type SkillName = Annotated[
    str, AfterValidator(_skill_name), StringConstraints(min_length=1, max_length=64)
]
type Description = Annotated[str, StringConstraints(min_length=1, max_length=1024)]


class SkillInfo(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, hide_input_in_errors=True)
    __hash__ = None
    name: SkillName
    description: Description
    metadata: Mapping[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _immutable(self):
        if not self.description.strip():
            raise ValueError("Skill descriptions cannot be blank")
        try:
            object.__setattr__(self, "metadata", freeze(self.metadata))
        except TypeError as error:
            raise ValueError("Skill metadata must contain finite JSON values") from error
        return self

    @field_serializer("metadata")
    def _serialize_metadata(self, value: Mapping[str, Any]) -> dict[str, Any]:
        return to_dict(value)


@dataclass(frozen=True, slots=True)
class SkillDirectory:
    root: Traversable


@dataclass(frozen=True, slots=True)
class SkillCollection:
    root: Traversable


class Skill(SkillInfo):
    __hash__ = None
    instructions: str

    @classmethod
    def from_dir(cls, root: str | PathLike[str] | Traversable) -> SkillDirectory:
        return SkillDirectory(_location(root))

    @classmethod
    def scan(cls, root: str | PathLike[str] | Traversable) -> SkillCollection:
        return SkillCollection(_location(root))


type SkillSource = Skill | SkillDirectory | SkillCollection


class SkillReader(Protocol):
    """Access the contents behind a discovered skill for its mount's lifetime."""

    async def instructions(self) -> str:
        """Read the instruction body of SKILL.md."""
        ...

    async def files(self) -> tuple[str, ...]:
        """List known resource paths relative to SKILL.md."""
        ...

    async def read_file(self, path: str) -> str:
        """Read one UTF-8 resource within the skill directory."""
        ...


@dataclass(frozen=True, slots=True)
class SkillEntry:
    __hash__ = None
    info: SkillInfo
    plugin: str
    source: Skill | SkillDirectory | SkillReader
    shadows: tuple[str, ...] = ()


class LoadedSkill(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    name: SkillName
    instructions: str
    directory: Path | None = None
    files: tuple[str, ...] = ()


def _location(root: str | PathLike[str] | Traversable) -> Traversable:
    match root:
        case str() | PathLike():
            return Path(root)
        case _:
            return root
