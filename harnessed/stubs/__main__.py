import argparse
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from .files import sources, update_stub

_POLL_SECONDS = 1.0


@dataclass(frozen=True, slots=True)
class _Stamp:
    source_ns: int | None
    target_ns: int | None


def _mtime_ns(path: Path) -> int | None:
    return path.stat().st_mtime_ns if path.exists() else None


def _main() -> int:
    parser = argparse.ArgumentParser(description="Generate type stubs for Harnessed plugins.")
    parser.add_argument("paths", nargs="+", type=Path, help="Python files or package directories")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Fail on missing or stale stubs")
    mode.add_argument("--watch", action="store_true", help="Regenerate when sources change")
    args = parser.parse_args()
    seen: dict[Path, _Stamp] = {}
    while True:
        try:
            status = _sync(args.paths, seen, check=args.check)
            if not args.watch:
                return status
        except (ValueError, OSError) as exc:
            print(exc, file=sys.stderr)
            if not args.watch:
                return 2
        time.sleep(_POLL_SECONDS)


def _sync(paths: list[Path], seen: dict[Path, _Stamp], *, check: bool) -> int:
    status = 0
    for source in sources(paths):
        target = source.with_suffix(".pyi")
        stamp = _Stamp(_mtime_ns(source), _mtime_ns(target))
        if seen.get(source) == stamp:
            continue
        seen[source] = stamp
        try:
            if update_stub(source, target, check=check):
                seen[source] = _Stamp(stamp.source_ns, _mtime_ns(target))
                print(f"{'Outdated' if check else 'Updated'} {target}", flush=True)
                if check and not status:
                    status = 1
        except (ValueError, SyntaxError, OSError) as exc:
            print(exc, file=sys.stderr)
            status = 2
    return status


if __name__ == "__main__":
    try:
        sys.exit(_main())
    except KeyboardInterrupt:
        sys.exit(0)
