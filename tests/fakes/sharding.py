"""Deterministic file-level sharding for CI (`--shard N/M`), ignoring other shards' files before import."""

from functools import cache
from pathlib import Path

# Measured relative weights (M4 CPU-seconds) of the heavier test files so LPT bin-packing keeps every shard even.
# New test files default to DEFAULT_WEIGHT and are placed automatically without updating this table.
DEFAULT_WEIGHT = 0.5
# Both files import `tlc` (which imports `jdk4py`), so pinning them to the last shard lets the other shards skip
# installing `jdk4py` and restoring the TLC cache.
FORMAL_FILES = ("tests/test_formal.py", "tests/test_ci.py")
# Reserved weight on the last shard for Go cache restore, `hooks/go.py test`, TLC cache restore, and `jdk4py`.
FORMAL_RESERVE = 24.0
WEIGHTS: dict[str, float] = {
    "tests/test_end_to_end.py": 31.9,
    "tests/test_check.py": 14.0,
    "tests/test_job_life.py": 13.0,
    "tests/sites/test_instagram.py": 13.0,
    "tests/test_breaks.py": 9.6,
    "tests/test_screen.py": 8.2,
    "tests/test_guard.py": 6.4,
    "tests/test_door_setup.py": 6.4,
    "tests/test_one_job.py": 6.2,
    "tests/test_private_address.py": 5.3,
    "tests/test_screen_drawn.py": 4.9,
    "tests/test_fetch.py": 4.7,
    "tests/test_followed.py": 4.5,
    "tests/test_door.py": 4.2,
    "tests/test_funnel.py": 3.9,
    "tests/test_off_is_off.py": 3.2,
    "tests/test_instagram_stamp.py": 3.1,
    "tests/test_resume.py": 3.1,
    "tests/test_uninstall.py": 2.7,
    "tests/test_keep_days.py": 2.6,
    "tests/test_audit.py": 2.2,
    "tests/test_mcp.py": 1.8,
    "tests/test_loops.py": 1.5,
    "tests/sites/test_x.py": 1.1,
    "tests/test_install.py": 1.1,
    "tests/test_setup.py": 1.0,
    "tests/test_build_tools.py": 0.9,
}


def parse(spec: str) -> tuple[int, int]:
    parts = spec.split("/")
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        raise ValueError(f"--shard must be N/M (e.g. 1/5), got {spec!r}")
    index, total = int(parts[0]), int(parts[1])
    if not (1 <= index <= total):
        raise ValueError(f"--shard index must be in 1..{total}, got {spec!r}")
    return index, total


@cache
def plan(root: Path, total: int) -> dict[str, int]:
    """Assign every `tests/**/test_*.py` under `root` to a 1-based shard in `1..total`."""
    files = sorted(path.relative_to(root).as_posix() for path in (root / "tests").rglob("test_*.py"))
    totals = [0.0] * total
    assigned: dict[str, int] = {}
    pinned = [file for file in FORMAL_FILES if file in files]
    if pinned:
        for file in pinned:
            assigned[file] = total
        totals[total - 1] += FORMAL_RESERVE
    rest = [file for file in files if file not in assigned]
    for file in sorted(rest, key=lambda path: (-WEIGHTS.get(path, DEFAULT_WEIGHT), path)):
        bucket = min(range(total), key=lambda i: totals[i])
        assigned[file] = bucket + 1
        totals[bucket] += WEIGHTS.get(file, DEFAULT_WEIGHT)
    return assigned
