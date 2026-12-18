# SPDX-License-Identifier: AGPL-3.0-or-later
"""How much more memory this process may take, in megabytes.

One number, read in two places: the memory-pressure guard between an
analyzer's files (``analyze.base._check_memory_pressure``) stops the run when
it falls below ``HYPERGUMBO_MIN_MEMORY_MB``, and the run-status heartbeat
prints it (``mem free 3.2 GB``), so a reader of the heartbeat sees the margin
the guard is about to judge.

THE MACHINE'S ANSWER IS ``MemAvailable`` from ``/proc/meminfo``: free memory
plus what the kernel can reclaim (page cache, reclaimable slab) without
swapping.

A CONTAINER'S ANSWER IS ITS CGROUP'S. Inside a container ``/proc/meminfo``
describes the host, and the container is killed at its own limit long before
the host runs short. So where a memory limit applies at the cgroup root this
process sees (``/sys/fs/cgroup`` under cgroup v2, ``/sys/fs/cgroup/memory``
under v1), the headroom is the smaller of ``MemAvailable`` and the limit less
the cgroup's working set. The working set is the usage less the inactive file
pages (``inactive_file`` in v2's ``memory.stat``, ``total_inactive_file`` in
v1's), the measure kubelet evicts on: usage counts page cache, which the
kernel reclaims at the limit, and a run that reads many files fills the cache
up to the limit. Counted as used, that cache would read as no headroom and
stop a healthy run.

A limit of ``max`` (v2) or a v1 limit above the host's memory changes
nothing: the minimum picks ``MemAvailable``. A file that is missing or does
not parse is passed over, and where nothing can be read (not Linux) the
answer is ``None``, which the guard and the heartbeat read as "not known".

NOT READ: a limit on a cgroup below the root this process sees (a host whose
cgroup namespace is shared, with a limit set on the session's own slice), and
swap. Each read opens at most five small files; the guard reads once per
analysed file and the heartbeat once per beat.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

_MB = 1024 * 1024

MEMINFO = Path("/proc/meminfo")
CGROUP_V2_ROOT = Path("/sys/fs/cgroup")
CGROUP_V1_ROOT = Path("/sys/fs/cgroup/memory")

#: (limit file, usage file, ``memory.stat`` key of the inactive file pages)
#: for each cgroup version.
_V2 = ("memory.max", "memory.current", "inactive_file")
_V1 = ("memory.limit_in_bytes", "memory.usage_in_bytes", "total_inactive_file")


def _read(path: Path) -> Optional[str]:
    try:
        return path.read_text(encoding="ascii", errors="replace")
    except OSError:
        return None


def meminfo_available_mb(meminfo: Path = MEMINFO) -> Optional[int]:
    """``MemAvailable`` in megabytes, or ``None`` when it cannot be read."""
    text = _read(meminfo)
    for line in (text or "").splitlines():
        if line.startswith("MemAvailable:"):
            fields = line.split()
            if len(fields) >= 2 and fields[1].isdigit():
                return int(fields[1]) // 1024
    return None


def cgroup_headroom_mb(root: Path, files: "tuple[str, str, str]") -> Optional[int]:
    """The limit less the working set of the cgroup at ``root``, in megabytes.

    ``None`` when no limit applies there (``max``, or a file missing or not
    a number). The inactive file pages are taken off the usage when
    ``memory.stat`` names them; without them the usage counts whole.
    """
    limit_name, usage_name, inactive_key = files
    limit = (_read(root / limit_name) or "").strip()
    usage = (_read(root / usage_name) or "").strip()
    if not (limit.isdigit() and usage.isdigit()):
        return None
    inactive = 0
    for line in (_read(root / "memory.stat") or "").splitlines():
        key, _, value = line.partition(" ")
        if key == inactive_key and value.strip().isdigit():
            inactive = int(value)
            break
    working_set = max(0, int(usage) - inactive)
    return max(0, int(limit) - working_set) // _MB


def available_memory_mb(
    meminfo: Path = MEMINFO,
    cgroup_v2: Path = CGROUP_V2_ROOT,
    cgroup_v1: Path = CGROUP_V1_ROOT,
) -> Optional[int]:
    """The memory this process may still take, in megabytes (see the module
    docstring), or ``None`` when nothing could be read."""
    known = [
        mb for mb in (
            meminfo_available_mb(meminfo),
            cgroup_headroom_mb(cgroup_v2, _V2),
            cgroup_headroom_mb(cgroup_v1, _V1),
        )
        if mb is not None
    ]
    return min(known) if known else None


def format_headroom(mb: int) -> str:
    """``3.2 GB`` from 1024 MB up, ``512 MB`` below."""
    return f"{mb / 1024:.1f} GB" if mb >= 1024 else f"{mb} MB"
