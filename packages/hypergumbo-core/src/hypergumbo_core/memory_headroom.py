# SPDX-License-Identifier: AGPL-3.0-or-later
"""How much more memory this process may take, and the guard that stops a run on it.

One number, read in two places: the memory-pressure guard
(:func:`check_memory_pressure`) stops the run when it falls below
``HYPERGUMBO_MIN_MEMORY_MB``, and the run-status heartbeat prints it (``mem
free 3.2 GB``), so a reader of the heartbeat sees the margin the guard is
about to judge.

WHERE THE GUARD RUNS. It must fire in every analysis loop, and the analyzers
do not share one loop, so it sits where every loop passes: before each file
``discovery.find_files`` yields (analyzers and the content-scanning linkers
find their files there) and each file a finder of its own admits
(``discovery.within_file_budget``), before each file's body in
``analyze.base.skipping_failed_file`` (the per-file guard of the loops of
their own), per file in both passes of ``TreeSitterAnalyzer``'s shared loop,
before each linker (``linkers.registry._run_linker_with_cache``), at each
run-status phase (``run_status.phase``: the survey's and the sketch's
phases) and when a slice starts (``slice.slice_graph``).
``test_memory_guard_every_analyzer`` runs every registered analyzer under a
threshold no machine meets and fails on one whose loop reaches none of
these. Raised, :class:`MemoryPressureError` stops the run: nothing on the
run's path contains a ``MemoryError``, and ``cli`` exits 75.

ITS COST is one ``time.monotonic()`` call while the last reading stands. A
reading of at least twice the threshold stands for ``_READ_INTERVAL_S``
(0.1 s) for the same reader and threshold; a reading closer to the threshold
does not stand, so near the limit every check reads again.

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

import os
import time
from pathlib import Path
from typing import Any, Optional

from . import kept_work

#: The headroom (MB) below which the guard stops the run. Low (512 MB)
#: because it is a last-resort safety net; the bakeoff scripts and smart-test
#: keep higher thresholds of their own. 0 turns the check off.
MIN_AVAILABLE_MB = int(os.environ.get("HYPERGUMBO_MIN_MEMORY_MB", "512"))

#: How long a reading of at least twice the threshold stands, in seconds.
_READ_INTERVAL_S = 0.1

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


class MemoryPressureError(MemoryError):
    """The headroom fell below ``HYPERGUMBO_MIN_MEMORY_MB`` between two units
    of work (files, linkers, phases).

    The run stops: no loop or orchestrator contains it, and ``cli`` answers
    it with ``EXIT_OUT_OF_MEMORY`` and writes no map. It carries the numbers
    and the place, so the message can say which pass, phase and file, and
    how to change the threshold.
    """

    def __init__(
        self, message: str = "", *, available_mb: Optional[int] = None,
        threshold_mb: Optional[int] = None, pass_id: str = "", phase: str = "",
        path: str = "",
    ) -> None:
        self.available_mb = available_mb
        self.threshold_mb = threshold_mb
        self.pass_id = pass_id
        self.phase = phase
        self.path = path
        if not message:
            where = " ".join(filter(None, (
                f"in pass {pass_id}" if pass_id else "",
                f"({phase})" if phase else "",
                f"before {path}" if path else "",
            )))
            message = (
                f"Available memory ({available_mb} MB) is below the threshold "
                f"HYPERGUMBO_MIN_MEMORY_MB ({threshold_mb} MB)"
                + (f" {where}" if where else "")
                + ". Set HYPERGUMBO_MIN_MEMORY_MB to a lower number of MB to "
                "change the threshold, or to 0 to turn the check off."
            )
        super().__init__(message)


#: What an indexer prints when it could not get memory: node, the JVM, Go, Rust.
_RAN_OUT = (
    b"JavaScript heap out of memory", b"java.lang.OutOfMemoryError",
    b"runtime: out of memory", b"memory allocation of ",
)
#: A program the system killed (signal 9), as Python and as a shell report it.
_KILLED = (-9, 137)


def stop_if_indexer_ran_out(name: str, returncode: int, printed: bytes) -> None:
    """Raise :class:`MemoryPressureError` when a type checker's indexer failed
    for lack of memory.

    Any other failure of an indexer leaves the run to go on without it, with a
    warning. This one stops the run (owner ruling, 2027-01-01): the machine is
    short of memory for everything after it too, and whoever started a run with
    a type checker must not take its result for one.
    """
    if returncode in _KILLED:
        why = f"{name} was killed (exit {returncode}), which the system does when memory runs out"
    elif returncode and any(said in printed for said in _RAN_OUT):
        why = f"{name} ran out of memory (exit {returncode})"
    else:
        return
    node = (
        " Its own limit can be raised with NODE_OPTIONS=--max-old-space-size=<MB>."
        if _RAN_OUT[0] in printed else "")
    raise MemoryPressureError(
        f"{why}.{node} Free some memory, or run without type checkers: --backend tree-sitter.")


#: The last reading that stands: (reader, threshold, until), or None.
_standing: "Optional[tuple[Any, int, float]]" = None


def check_memory_pressure(  # nosec B107 - pass_id names a pass, not a password
    pass_id: str = "", phase: str = "", path: Any = "",
) -> None:
    """Raise :class:`MemoryPressureError` when the headroom is below the threshold.

    Called between units of work, with the pass, the phase and the file
    about to be taken, which the error names. Nothing is read when the
    threshold is 0 or while a reading of twice the threshold stands (module
    docstring), and an unknown headroom (not Linux) passes.
    """
    global _standing
    threshold = MIN_AVAILABLE_MB
    if threshold <= 0:
        return  # Disabled via env var
    # The standing reading is work kept for later callers (kept_work): a
    # caller handed it runs no read.
    kept_work.used(check_memory_pressure)
    reader = available_memory_mb
    now = time.monotonic()
    standing = _standing
    if standing is not None and standing[0] is reader and standing[1] == threshold \
            and now < standing[2]:
        return
    with kept_work.filling(check_memory_pressure):
        available = reader()
        _standing = (
            (reader, threshold, now + _READ_INTERVAL_S)
            if available is not None and available >= 2 * threshold else None
        )
    if available is not None and available < threshold:
        raise MemoryPressureError(
            available_mb=available, threshold_mb=threshold,
            pass_id=pass_id, phase=phase, path=str(path),
        )
