from pathlib import Path
from typing import override

from setuptools.command.build_py import build_py

from .files import update_stub


class BuildPy(build_py):
    """Setuptools build_py command for plugins distributed with generated event namespaces."""

    @override
    def run(self) -> None:
        super().run()
        if self.dry_run:
            return
        for package, module, filename in self.find_all_modules():
            source = Path(filename)
            output = (
                source
                if self.editable_mode
                else Path(self.get_module_outfile(self.build_lib, package.split("."), module))
            )
            target = output.with_suffix(".pyi")
            update_stub(source, target, check=False)
            if package and target.is_file() and not self.editable_mode:
                marker = Path(self.build_lib, package.split(".")[0], "py.typed")
                if not marker.exists():
                    marker.touch()
