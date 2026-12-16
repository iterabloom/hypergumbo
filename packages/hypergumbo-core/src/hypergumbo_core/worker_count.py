# SPDX-License-Identifier: AGPL-3.0-or-later
"""How many threads the analyzer pool and a linker priority group get.

Both pools used ``min(tasks, os.cpu_count())``. This module keeps that rule
and adds one cap, the environment variable :data:`ENV`, so a run can be made
with fewer threads than the machine has. The incremental oracle
(``scripts/incremental-oracle full``) uses it to survey one tree with
different worker counts: output that changes with the worker count is output
that depends on thread timing, which no cache can reuse soundly (WI-juvar,
WI-zukib).

The cap changes how many threads run, never what runs or in which order the
results are collected, so it is not part of any cache key. A value that is
not a positive whole number is ignored rather than refused: a typo must not
stop an analysis.
"""
from __future__ import annotations

import os
from typing import Mapping, Optional

#: The environment variable that caps every pool.
ENV = "HYPERGUMBO_MAX_WORKERS"


def worker_count(
    tasks: int,
    *,
    environ: Optional[Mapping[str, str]] = None,
    cpus: Optional[int] = -1,
) -> int:
    """Threads for a pool of ``tasks`` tasks: at most one per task, one per
    CPU and :data:`ENV`'s value, and at least one.

    ``environ`` and ``cpus`` default to the live process's (``cpus=-1`` means
    "ask ``os.cpu_count()``"; ``None`` is what that call returns when it
    cannot tell).
    """
    env = os.environ if environ is None else environ
    cpu_total = os.cpu_count() if cpus == -1 else cpus
    count = min(tasks, cpu_total or 1)
    raw = env.get(ENV, "").strip()
    if raw.isdigit() and int(raw) > 0:
        count = min(count, int(raw))
    return max(1, count)
