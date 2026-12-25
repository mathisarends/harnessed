import base64
from hashlib import sha256
from pathlib import PureWindowsPath
from typing import Literal
from urllib.parse import quote, unquote, urlsplit

from fastmcp.skills import SkillResource
from mcp.types import TextResourceContents
from pydantic import AnyUrl

from harnessed.errors import RecordError
from harnessed.skills import SkillEntry, SkillInfo
from harnessed.tools import ToolError

from .transport import Connection


async def discover_skills(connection: Connection, plugin: str) -> tuple[SkillEntry, ...]:
    catalog = await connection.request(connection.client.list_skills())
    entries = []
    for skill in catalog:
        fields = dict(skill.frontmatter.root)
        del fields["name"], fields["description"]
        info = SkillInfo(
            name=skill.frontmatter.name, description=skill.frontmatter.description, metadata=fields
        )
        reader = _ResourceReader(connection, skill.uri, skill.resources)
        entries.append(SkillEntry(info, plugin, source=reader))
    return tuple(entries)


class _ResourceReader:
    def __init__(
        self, connection: Connection, uri: str, resources: list[SkillResource] | Literal["dynamic"]
    ) -> None:
        self._connection = connection
        self._uri = uri
        self._manifest = None if resources == "dynamic" else _manifest(uri, resources)

    async def files(self) -> tuple[str, ...]:
        return () if self._manifest is None else tuple(sorted(self._manifest))

    async def instructions(self) -> str:
        text = await self.read_file("SKILL.md")
        lines = iter(text.splitlines(keepends=True))
        if next(lines, "").lstrip("\ufeff").strip() == "---":
            for line in lines:
                if line.rstrip("\r\n \t") == "---":
                    return "".join(lines)
        raise ToolError("Invalid MCP skill frontmatter")

    async def read_file(self, path: str) -> str:
        _check_path(path)
        resource = None
        if self._manifest is not None:
            resource = self._manifest.get(path)
            if resource is None:
                raise ToolError(f"Unknown MCP skill file: {path}")
            uri = resource.uri
        elif path == "SKILL.md":
            uri = self._uri
        else:
            base = urlsplit(self._uri)
            parent = base.path.rsplit("/", 1)[0]
            uri = base._replace(path=f"{parent}/{quote(path)}", query="", fragment="").geturl()
        client = self._connection.client
        blocks = await self._connection.request(client.read_resource(uri))
        if len(blocks) != 1 or blocks[0].uri != str(AnyUrl(uri)):
            raise ToolError("MCP resource response must contain the requested file exactly once")
        block = blocks[0]
        if isinstance(block, TextResourceContents):
            data = block.text.encode("utf-8")
        else:
            data = base64.b64decode(block.blob, validate=True)
        if resource is not None and (
            len(data) != resource.size or f"sha256:{sha256(data).hexdigest()}" != resource.digest
        ):
            raise ToolError(f"MCP skill integrity check failed for {path}")
        return data.decode("utf-8")


def _manifest(uri: str, resources: list[SkillResource]) -> dict[str, SkillResource]:
    base = unquote(urlsplit(uri).path).rsplit("/", 1)[0] + "/"
    manifest: dict[str, SkillResource] = {}
    for entry in resources:
        path = unquote(urlsplit(entry.uri).path)
        if not path.startswith(base):
            raise RecordError("MCP skill resource outside its directory")
        relative = path[len(base) :]
        _check_path(relative)
        if relative in manifest:
            raise RecordError(f"Duplicate MCP skill path: {relative}")
        manifest[relative] = entry
    return manifest


def _check_path(path: str) -> None:
    invalid_part = any(part in {"", ".", ".."} for part in path.split("/"))
    invalid_character = any(char == "\\" or ord(char) < 32 for char in path)
    if invalid_part or invalid_character or PureWindowsPath(path).drive:
        raise ToolError("MCP skill file paths must stay inside the skill directory")
