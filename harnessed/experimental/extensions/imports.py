import builtins
import sys
from collections.abc import Mapping, Sequence
from importlib import import_module
from importlib.abc import Loader, PathEntryFinder
from importlib.machinery import ModuleSpec
from importlib.util import module_from_spec
from itertools import count
from pathlib import Path
from types import CodeType, ModuleType
from typing import override

from harnessed.plugin import Plugin
from harnessed.tools import ToolError

from .sources import SHARED_MODULES, ExtensionSources

_LOADS = count(1)


class ExtensionImports(PathEntryFinder):
    def __init__(self, sources: ExtensionSources, directory: Path) -> None:
        self._sources = sources
        self._directory = directory.resolve()
        self._name = f"_harnessed_extension_{sources.name}_{next(_LOADS)}"
        self._entry = str(self._directory / self._name)
        self._builtins = {**vars(builtins), "__import__": self._import}

    def open(self) -> Plugin:
        spec = ModuleSpec(self._name, loader=None, is_package=True)
        spec.submodule_search_locations = [self._entry]
        sys.modules[self._name] = module_from_spec(spec)
        sys.path_importer_cache[self._entry] = self
        module = import_module(f"{self._name}.{self._sources.name}")
        return _plugin_class(module)()

    def close(self) -> None:
        sys.path_importer_cache.pop(self._entry, None)
        for name in self._sources.modules:
            sys.modules.pop(f"{self._name}.{name}", None)
        sys.modules.pop(self._name, None)

    @override
    def find_spec(self, fullname: str, target: ModuleType | None = None) -> ModuleSpec | None:
        name = fullname.removeprefix(f"{self._name}.")
        source = self._sources.modules.get(name)
        if source is None:
            return None
        filename = self._sources.filename(source)
        code = compile(source.data, filename, "exec", dont_inherit=True)
        loader = _SnapshotLoader(code, self._builtins)
        spec = ModuleSpec(fullname, loader, origin=str(self._directory / source.path))
        spec.has_location = True
        if source.package:
            spec.submodule_search_locations = [self._entry]
        return spec

    def _import(  # smelt: ignore[complexity/excess-positional-parameters] -- Matches __import__.
        self,
        name: str,
        globals_: dict[str, object] | None = None,
        locals_: Mapping[str, object] | None = None,
        fromlist: Sequence[str] = (),
        level: int = 0,
    ) -> ModuleType:
        top = name.partition(".")[0]
        qualified = f"{self._name}.{name}"
        try:
            if level or top not in self._sources.modules or top in SHARED_MODULES:
                return builtins.__import__(name, globals_, locals_, fromlist, level)
            if fromlist:
                return builtins.__import__(qualified, globals_, locals_, fromlist)
            import_module(qualified)
        except ModuleNotFoundError as error:
            self._detach(error)
            raise
        return sys.modules[f"{self._name}.{top}"]

    def _detach(self, error: ModuleNotFoundError) -> None:
        prefix = f"{self._name}."
        if error.name is not None and error.name.startswith(prefix):
            error.name = None
            error.msg = error.msg.replace(prefix, "")


class _SnapshotLoader(Loader):
    def __init__(self, code: CodeType, local_builtins: dict[str, object]) -> None:
        self._code = code
        self._builtins = local_builtins

    @override
    def exec_module(self, module: ModuleType) -> None:
        module.__dict__["__builtins__"] = self._builtins
        exec(self._code, module.__dict__)


def _plugin_class(module: ModuleType) -> type[Plugin]:
    found = [value for value in vars(module).values() if _defined_plugin(value, module)]
    if len(found) != 1:
        raise ToolError(
            "An extension file must define exactly one Plugin subclass; "
            f"this one defines {len(found)}."
        )
    return found[0]


def _defined_plugin(value: object, module: ModuleType) -> bool:
    if not isinstance(value, type) or not issubclass(value, Plugin):
        return False
    return value.__module__ == module.__name__
