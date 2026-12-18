# SPDX-License-Identifier: AGPL-3.0-or-later
"""How much memory the Node.js indexers may use (scip-python, scip-typescript).

Node stops a program when its heap reaches a limit, and the default limit is
about 4 GB whatever the machine has. A repository of a few thousand files needs
more (this one needs over 8), and the indexer then dies with "JavaScript heap
out of memory" on a machine with memory to spare.

So the limit is set from the machine: two thirds of its memory, leaving the
rest for hypergumbo itself, which holds the map while the indexer runs. It is a
ceiling, not a reservation: a small repository uses no more than before.

TWO CASES ARE LEFT ALONE. A user who set the limit in ``NODE_OPTIONS`` keeps
it. And where two thirds is not above node's own default there is nothing to
raise, so nothing is set: this never lowers the limit.

THE MACHINE'S MEMORY is the smaller of the physical memory and the cgroup
limit, since a container sees its host's memory but is killed at its own limit.
Where neither can be read (no ``os.sysconf``) nothing is set.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping, Optional

#: Node's own default on a 64-bit machine with memory to spare, in megabytes.
NODE_DEFAULT_MB = 4096
_MB = 1024 * 1024
_CGROUP_LIMIT = Path("/sys/fs/cgroup/memory.max")


def machine_memory_mb(cgroup_limit: Path = _CGROUP_LIMIT) -> Optional[int]:
    """The memory this process can use, in megabytes, or None when it cannot be told."""
    try:
        memory = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (AttributeError, ValueError, OSError):
        return None
    try:
        allowed = cgroup_limit.read_text(encoding="ascii").strip()
    except OSError:
        allowed = "max"
    if allowed.isdigit():
        memory = min(memory, int(allowed))
    return memory // _MB


def with_heap_limit(environ: Mapping[str, str], *, memory_mb: Optional[int] = None) -> "dict[str, str]":
    """``environ`` with node's heap limit raised to two thirds of the machine's memory."""
    child = dict(environ)
    options = child.get("NODE_OPTIONS", "")
    if "max-old-space-size" in options.replace("_", "-"):
        return child
    memory = machine_memory_mb() if memory_mb is None else memory_mb
    limit = 0 if memory is None else memory * 2 // 3
    if limit > NODE_DEFAULT_MB:
        child["NODE_OPTIONS"] = f"{options} --max-old-space-size={limit}".strip()
    return child
