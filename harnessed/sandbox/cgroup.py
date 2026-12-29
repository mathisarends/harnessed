from pathlib import Path

from harnessed.errors import SandboxError

from .config import BYTES_PER_MIB, SandboxLimits


def verify_limits(
    group: str, limits: SandboxLimits, *, cgroup_root: Path = Path("/sys/fs/cgroup")
) -> None:
    root = cgroup_root.resolve(strict=True)
    path = (root / group.lstrip("/")).resolve(strict=True)
    if not path.is_relative_to(root) or path == root:
        raise SandboxError("Invalid sandbox control group")
    expected = {
        "memory.max": limits.memory_mb * BYTES_PER_MIB,
        "memory.swap.max": 0,
        "pids.max": limits.max_processes,
    }
    for name, maximum in expected.items():
        value = (path / name).read_text().strip()
        if value == "max" or int(value) > maximum:
            raise SandboxError(f"Required resource limit was not enforced: {name}")
    quota, period = (path / "cpu.max").read_text().split()
    if quota == "max" or int(quota) / int(period) > limits.cpus + 0.001:
        raise SandboxError("Required CPU quota was not enforced")
