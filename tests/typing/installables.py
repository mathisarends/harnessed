from typing import assert_type, override

from harnessed import Plugin, needs
from harnessed.experimental import Installable, Installables


async def vendor(run: Installable.Run) -> None:
    await run(["vendor", "ensure", "analyze"])


class Media(Plugin):
    installer = needs(Installables)

    @override
    def installables(self) -> list[Installable]:
        return [
            Installable.uv("yt-dlp"),
            Installable.apt("ffmpeg"),
            Installable.npm("prettier"),
            Installable.cargo("ripgrep"),
            Installable.go("example.com/cli@v1.0.0"),
            Installable.pip("pandas"),
            Installable.require("git"),
            Installable.binary(url="https://example.com/cli", sha256="a" * 64),
            Installable.bundled("bin/extract"),
            Installable.custom("analyze", ensure=vendor),
        ]

    async def inspect_packages(self) -> None:
        entries = await self.installer.list_installables()
        assert_type(entries[0].name, str)
        result = await self.installer.ensure_installable("prettier", manager="npm")
        assert_type(result, str)


policy = Installables(
    on_mount=True, allow=[Installable.uv("yt-dlp"), Installable.custom("analyze", ensure=vendor)]
)
