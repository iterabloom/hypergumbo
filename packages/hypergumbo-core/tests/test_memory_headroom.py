# SPDX-License-Identifier: AGPL-3.0-or-later
"""The headroom the memory guard and the heartbeat read, from fake files."""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.memory_headroom import (
    MemoryPressureError,
    available_memory_mb,
    cgroup_headroom_mb,
    format_headroom,
    meminfo_available_mb,
    stop_if_indexer_ran_out,
)

_MB = 1024 * 1024
_V2 = ("memory.max", "memory.current", "inactive_file")


def _meminfo(tmp_path: Path, available_kb: int) -> Path:
    path = tmp_path / "meminfo"
    path.write_text(
        "MemTotal:       16000000 kB\n"
        "MemFree:         1000000 kB\n"
        f"MemAvailable:   {available_kb} kB\n"
    )
    return path


def _cgroup(root: Path, files: "dict[str, str]") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (root / name).write_text(text)
    return root


def test_meminfo_gives_mem_available_in_mb(tmp_path: Path) -> None:
    assert meminfo_available_mb(_meminfo(tmp_path, 4096 * 1024)) == 4096


def test_meminfo_missing_or_without_the_line_is_not_known(tmp_path: Path) -> None:
    assert meminfo_available_mb(tmp_path / "absent") is None
    (tmp_path / "odd").write_text("MemTotal: 1 kB\nMemAvailable: lots\n")
    assert meminfo_available_mb(tmp_path / "odd") is None


def test_no_cgroup_limit_leaves_the_host_number(tmp_path: Path) -> None:
    v2 = _cgroup(tmp_path / "v2", {"memory.max": "max\n", "memory.current": "1000\n"})
    assert available_memory_mb(
        _meminfo(tmp_path, 3000 * 1024), v2, tmp_path / "no-v1",
    ) == 3000


def test_a_v2_limit_below_the_host_number_wins(tmp_path: Path) -> None:
    v2 = _cgroup(tmp_path / "v2", {
        "memory.max": f"{2048 * _MB}\n",
        "memory.current": f"{1536 * _MB}\n",
    })
    assert available_memory_mb(
        _meminfo(tmp_path, 20000 * 1024), v2, tmp_path / "no-v1",
    ) == 512


def test_inactive_file_pages_are_not_counted_as_used(tmp_path: Path) -> None:
    # Page cache filled the cgroup to its limit; most of it is inactive and
    # the kernel reclaims it at the limit, so it is headroom.
    v2 = _cgroup(tmp_path / "v2", {
        "memory.max": f"{2048 * _MB}\n",
        "memory.current": f"{2048 * _MB}\n",
        "memory.stat": f"anon {512 * _MB}\ninactive_file {1024 * _MB}\nactive_file 0\n",
    })
    assert cgroup_headroom_mb(v2, _V2) == 1024


def test_a_v1_limit_counts_the_same_way(tmp_path: Path) -> None:
    v1 = _cgroup(tmp_path / "v1", {
        "memory.limit_in_bytes": f"{1024 * _MB}\n",
        "memory.usage_in_bytes": f"{1000 * _MB}\n",
        "memory.stat": f"cache 0\ntotal_inactive_file {200 * _MB}\n",
    })
    assert available_memory_mb(
        _meminfo(tmp_path, 20000 * 1024), tmp_path / "no-v2", v1,
    ) == 224


def test_usage_over_the_limit_is_no_headroom_not_a_negative_one(tmp_path: Path) -> None:
    v2 = _cgroup(tmp_path / "v2", {
        "memory.max": f"{100 * _MB}\n", "memory.current": f"{300 * _MB}\n",
    })
    assert cgroup_headroom_mb(v2, _V2) == 0


def test_a_limit_without_a_usage_is_passed_over(tmp_path: Path) -> None:
    v2 = _cgroup(tmp_path / "v2", {"memory.max": f"{100 * _MB}\n"})
    assert cgroup_headroom_mb(v2, _V2) is None


def test_nothing_readable_is_not_known(tmp_path: Path) -> None:
    assert available_memory_mb(
        tmp_path / "a", tmp_path / "b", tmp_path / "c",
    ) is None


def test_only_a_cgroup_readable_is_its_number(tmp_path: Path) -> None:
    v2 = _cgroup(tmp_path / "v2", {
        "memory.max": f"{900 * _MB}\n", "memory.current": f"{100 * _MB}\n",
    })
    assert available_memory_mb(tmp_path / "none", v2, tmp_path / "none") == 800


def test_format_headroom() -> None:
    assert format_headroom(3277) == "3.2 GB"
    assert format_headroom(1024) == "1.0 GB"
    assert format_headroom(512) == "512 MB"
    assert format_headroom(0) == "0 MB"


@pytest.mark.parametrize("returncode, printed, says", [
    (-9, b"", "scip-x was killed (exit -9)"),
    (137, b"", "scip-x was killed (exit 137)"),
    (1, b"fatal error: runtime: out of memory", "scip-x ran out of memory (exit 1)."),
    (134, b"FATAL ERROR: JavaScript heap out of memory", "--max-old-space-size"),
])
def test_an_indexer_out_of_memory_stops_the_run(returncode: int, printed: bytes, says: str) -> None:
    with pytest.raises(MemoryPressureError) as stopped:
        stop_if_indexer_ran_out("scip-x", returncode, printed)
    assert says in str(stopped.value)


@pytest.mark.parametrize("returncode, printed", [(1, b"no tsconfig.json"), (0, b"runtime: out of memory")])
def test_any_other_end_of_an_indexer_lets_the_run_go_on(returncode: int, printed: bytes) -> None:
    stop_if_indexer_ran_out("scip-x", returncode, printed)
