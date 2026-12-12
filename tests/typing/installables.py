from typing import assert_type, override

from harnessed import Plugin, needs
from harnessed.experimental import (
    AptPackage,
    Installable,
    InstallableInfo,
    Installables,
    InstallCommand,
    InstallMode,
    NpmTool,
    UvTool,
)


class VendorTool:
    manager = "vendor"
    name = "analyze"
    version = None

    async def ensure(self, run: InstallCommand) -> None:
        await run(["vendor", "ensure", self.name])


class Media(Plugin):
    installer = needs(Installables)

    @override
    def installables(self) -> list[Installable]:
        return [UvTool("yt-dlp"), AptPackage("ffmpeg"), NpmTool("prettier"), VendorTool()]

    async def inspect_packages(self) -> None:
        entries = await self.installer.list_installables()
        assert_type(entries, tuple[InstallableInfo, ...])
        result = await self.installer.ensure_installable("prettier", manager="npm")
        assert_type(result, str)


policy = Installables(
    mode=InstallMode.ON_MOUNT, allow=[UvTool("yt-dlp"), NpmTool("prettier"), VendorTool()]
)
