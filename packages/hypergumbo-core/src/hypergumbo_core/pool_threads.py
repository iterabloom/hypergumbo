# SPDX-License-Identifier: AGPL-3.0-or-later
"""How many threads the analyzer pool and a linker priority group get.

One per task and one per CPU at most, and no more than the environment
variable :data:`ENV` says. ``scripts/compare-surveys full`` sets it to survey
one tree with different thread counts: output that changes with the count
depends on thread timing, and no cache can reuse such output soundly.

The cap changes how many threads run, never what runs or in which order the
results are collected, so it is part of no cache key. A value that is not a
positive whole number is ignored: a typo must not stop an analysis.

Threads only. The processes an analyzer pass forks to share its files are
counted by :func:`forked_workers.worker_count`, which
``HYPERGUMBO_ANALYZER_WORKERS`` sets.
"""
from __future__ import annotations

import os
from typing import Mapping, Optional

#: The environment variable that caps every pool.
ENV = "HYPERGUMBO_MAX_THREADS"


def pool_threads(
    tasks: int,
    *,
    environ: Optional[Mapping[str, str]] = None,
    cpus: Optional[int] = None,
) -> int:
    """Threads for a pool of ``tasks`` tasks, at least one. ``environ`` and
    ``cpus`` default to the live process's."""
    env = os.environ if environ is None else environ
    count = min(tasks, cpus or os.cpu_count() or 1)
    raw = env.get(ENV, "").strip()
    if raw.isdecimal() and int(raw) > 0:
        count = min(count, int(raw))
    return max(1, count)
