from typing import assert_type

from harnessed import Plugin, PluginConfig
from harnessed.plugins import FileTools, ShellTools
from harnessed.plugins.shell import ShellToolsConfig


class CustomToolsConfig(PluginConfig):
    max_read_bytes: int = 100_000


class CustomTools(Plugin[CustomToolsConfig]):
    def limit(self) -> int:
        assert_type(self.config, CustomToolsConfig)
        return self.config.max_read_bytes


files = CustomTools(config=CustomToolsConfig(max_read_bytes=200))
assert_type(files.config, CustomToolsConfig)
CustomTools()  # ty: ignore[invalid-argument-type]
CustomTools(config=PluginConfig())  # ty: ignore[no-matching-overload]
CustomTools(max_read_bytes=200)  # ty: ignore[no-matching-overload]


class Observer(Plugin):
    pass


observer = Observer()


class GenericTools[ConfigT: CustomToolsConfig](Plugin[ConfigT]):
    def limit(self) -> int:
        return self.config.max_read_bytes


class ExtendedConfig(CustomToolsConfig):
    enabled: bool = True


class ExtendedTools(GenericTools[ExtendedConfig]):
    pass


assert_type(ExtendedTools(config=ExtendedConfig()).config, ExtendedConfig)
assert_type(files.create_instance(), CustomTools)
assert_type(FileTools().config, PluginConfig)
assert_type(ShellTools().config, ShellToolsConfig)
