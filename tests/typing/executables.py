from typing import assert_type, override

from harnessed import Executable, Plugin


class Media(Plugin):
    @override
    def executables(self) -> list[Executable]:
        return [Executable("ffmpeg"), Executable("yt-dlp", install="uv tool install yt-dlp")]


assert_type(Executable("ffmpeg").install, str | None)
