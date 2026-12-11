import builtins
import sys
from collections.abc import Mapping, Sequence
from importlib import import_module
from importlib.abc import Loader, PathEntryFinder
from importlib.machinery import ModuleSpec
from importlib.util import module_from_spec
from itertools import count
from pathlib import Path
from types import ModuleType
from typing import override

from .extension_sources import SHARED_MODULES, ExtensionSources, ModuleSource

_LOADS = count(1)


class ExtensionImports(PathEntryFinder):
    """Own one load's private package and resolve its modules from the source snapshot."""

    def __init__(self, path: Path, sources: ExtensionSources) -> None:
        self._sources = sources
        self._name = f"_harnessed_extension_{path.stem}_{next(_LOADS)}"
        # An absolute, private path entry survives importlib.invalidate_caches().
        self._entry = str(path.resolve() / self._name)
        self._builtins = {**vars(builtins), "__import__": self._import}

    def open(self, name: str) -> ModuleType:
        spec = ModuleSpec(self._name, loader=None, is_package=True)
        spec.submodule_search_locations = [self._entry]
        sys.modules[self._name] = module_from_spec(spec)
        sys.path_importer_cache[self._entry] = self
        return import_module(f"{self._name}.{name}")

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
        loader = _SnapshotLoader(source, self._builtins)
        spec = ModuleSpec(fullname, loader, origin=str(source.path))
        spec.has_location = True
        if source.directories:
            spec.submodule_search_locations = [self._entry]
        return spec

    def _import(  # smelt: ignore[CPX003] -- Python supplies all five import arguments positionally.
        self,
        name: str,
        globals_: dict[str, object] | None = None,
        locals_: Mapping[str, object] | None = None,
        fromlist: Sequence[str] = (),
        level: int = 0,
    ) -> ModuleType:
        top = name.partition(".")[0]
        if level or top not in self._sources.modules or top in SHARED_MODULES:
            return builtins.__import__(name, globals_, locals_, fromlist, level)
        qualified = f"{self._name}.{name}"
        if fromlist:
            return builtins.__import__(qualified, globals_, locals_, fromlist)
        import_module(qualified)
        return sys.modules[f"{self._name}.{top}"]


class _SnapshotLoader(Loader):
    def __init__(self, source: ModuleSource, local_builtins: dict[str, object]) -> None:
        self._source = source
        self._builtins = local_builtins

    @override
    def exec_module(self, module: ModuleType) -> None:
        module.__dict__["__builtins__"] = self._builtins
        code = compile(self._source.data, str(self._source.path), "exec", dont_inherit=True)
        exec(code, module.__dict__)
