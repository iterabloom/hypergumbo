# SPDX-License-Identifier: AGPL-3.0-or-later
"""At most two glibc malloc arenas for a ``hypergumbo`` process.

Why
---
glibc gives a thread that finds the main arena busy an arena of its own, up
to eight per core, and keeps the thread on it. Memory a thread frees goes
back to that arena, where only the threads using the same arena can reuse
it. The survey runs its analyzers and its linkers in thread pools, so on a
6-core machine a phase ends with a dozen arenas, each holding what its
threads freed: the syntax trees an analyzer parsed, the records a linker
built and dropped. The phases after it, mostly on the main thread, then
take fresh memory from the system beside the freed memory they cannot
reach, and the resident size grows by the sum of the arenas' high-water
marks rather than by what is alive. With two arenas the freed memory is
reused. Measured on a 1,914-file C++/Python tree: peak resident size before
the sketch's embedding model import 443 -> 387 MB, user CPU 112 -> 109 s,
output unchanged.

How
---
``mallopt(M_ARENA_MAX, 2)`` caps the number of arenas created after the
call; ``cli.main`` makes it before any pool starts. The environment variable
``MALLOC_ARENA_MAX`` does the same, but glibc reads it when the process
starts, so it cannot be set from here; when a user has set it, their value
stands and the call is not made. On a platform whose C library has no
``mallopt`` (macOS) nothing is done; musl's ``mallopt`` accepts the call and
does nothing. Python's own small-object allocator (objects up to 512 bytes)
does not use the arenas and is not affected.
"""
from __future__ import annotations

import ctypes
import os
import sys

#: glibc's ``M_ARENA_MAX`` parameter number (``malloc.h``).
M_ARENA_MAX = -8

#: The number of arenas: the main one and one for every other thread.
ARENA_LIMIT = 2


def limit_malloc_arenas() -> bool:
    """Cap glibc's malloc arenas at :data:`ARENA_LIMIT`; True when the cap was set.

    False, and nothing changed, off Linux, when the C library has no
    ``mallopt``, when it refuses the parameter, or when ``MALLOC_ARENA_MAX`` is
    set in the environment (the user's value stands).
    """
    if not sys.platform.startswith("linux") or "MALLOC_ARENA_MAX" in os.environ:
        return False
    try:
        mallopt = ctypes.CDLL(None).mallopt
    except (OSError, AttributeError):
        return False
    return bool(mallopt(M_ARENA_MAX, ARENA_LIMIT))
