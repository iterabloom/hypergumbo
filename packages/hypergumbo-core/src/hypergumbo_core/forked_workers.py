# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run one piece of work in several forked processes and collect their results.

How it works
------------
:func:`fork_map` forks ``n`` children of the calling process. Child ``i``
calls ``work(i)``, pickles what it returns, writes it to a pipe and leaves
with ``os._exit``, so it runs no ``atexit`` handler and flushes no buffer it
inherited. The parent reads every pipe to its end (all at once, so no child
blocks on a full pipe), reaps the children and unpickles. A child that
raised, died or wrote something that does not unpickle gives ``None`` in its
slot; the caller does that share of the work itself, so a failed worker
costs time and never output.

Why fork
--------
The work an analyzer hands out (Pass 2 of a share of its files) reads what
the process built before: the files' symbols, the global registry, the
analyzer's Pass-1 facts. A forked child has all of it already, at no copy
cost until a page is written. Before forking, ``gc.freeze()`` moves every
object to the permanent generation, so a collection in a child does not
write to (and so copy) the pages holding the parent's objects; the parent
unfreezes once every child has been forked.

Process-wide tables a child adds to
-----------------------------------
Some facts a child computes land in a table of its own process rather than
in what ``work`` returns: ``module_sets`` records each list of headers a C or
C++ call could come from, by a content hash the call's edge carries, and
finalize writes the list for every hash an edge names. Such a table is
registered with :func:`share_back` under the name of the module attribute
that holds it; a child sends back, by that name, the entries it added, and
the parent adds them to its own table (``setdefault``) before it returns that
child's result. A registered table must be a dict that only ever gains
entries, since a child sends what lies past the length it had at the fork.
A table whose module a child imports after the fork is sent whole, and the
parent imports that module to have the table to add to: a worker's first
import of a module must not lose what it adds there.

Setup done once, before the first fork
--------------------------------------
Some memos are loaded on first use and then kept for the process: the
language catalog that ``Edge.create`` reads loads every analyzer module (one
to three seconds). Filled in a child, such a memo is lost with it, and every
child of every fork pays for it again. A module registers the function that
fills it with :func:`before_fork`, and :func:`fork_map` calls each one in the
parent before it forks, so the children inherit the memo filled.

Forking a process that runs other threads
-----------------------------------------
The analyzers of one run share a thread pool, so the fork happens while
other threads run. A child has only the forking thread, and a lock another
thread held at the fork stays held in the child forever. The two locks the
analyzers' code takes on its way (the YAML parse memo of ``yaml_catalogs``
and the run-status line of ``run_status``) are made new in the child by
``os.register_at_fork`` hooks in their own modules; logging does the same
for its handlers, and CPython for the import lock.

Where it is used
----------------
Only on Linux by default, where ``fork`` is the platform's own way to start
a process; elsewhere (macOS forbids much in a forked child of a threaded
process, Windows has no fork) the work runs serially unless
``HYPERGUMBO_ANALYZER_WORKERS`` asks for workers. See :func:`worker_count`.
"""
from __future__ import annotations

import gc
import importlib
import itertools
import os
import pickle  # nosec B403 - unpickles only our own forked children's output
import selectors
import sys
import warnings
from typing import Any, Callable, Optional

from .safety_zones import worker_pipe_write

# Python warns at every fork of a process that runs other threads, since a
# lock one of them held stays held in the child. The module docstring says
# which locks the work takes and how each is made new in the child; the
# warning says nothing more, so it is not shown for these forks.
warnings.filterwarnings(
    "ignore", message=r"This process \(pid=\d+\) is multi-threaded",
    category=DeprecationWarning, module=__name__,
)

#: How many workers a pass may fork when ``HYPERGUMBO_ANALYZER_WORKERS`` does
#: not say: one per CPU this process may run on, at most this many.
DEFAULT_MAX_WORKERS = 8

#: Fewer items than this per worker, and the fork and the pickling cost more
#: than the work they share.
MIN_ITEMS_PER_WORKER = 16

#: The process-wide tables a child sends its new entries of back to the
#: parent (:func:`share_back`), by ``module:attribute`` name.
_SHARED_BACK: dict[str, dict[Any, Any]] = {}

#: What :func:`fork_map` did in this process: ``"workers"`` forked, and
#: ``"failed"`` among them (a ``None`` slot, whose share the caller then ran
#: itself). A run whose output matches a serial run's proves little if no
#: worker ran or one fell back, so ``parallel_parity`` reads these.
stats: dict[str, int] = {"workers": 0, "failed": 0}

#: What :func:`fork_map` calls before it forks (:func:`before_fork`).
_BEFORE_FORK: list[Callable[[], Any]] = []


def before_fork(fill: Callable[[], Any]) -> Callable[[], Any]:
    """Register ``fill``, a function that fills a process-wide memo, to be
    called in the parent before :func:`fork_map` forks, so its children
    inherit the memo filled instead of each filling it again. ``fill`` must
    be cheap once its memo is full (it is called before every fork) and
    change nothing a run's output reads. Returns ``fill``, so it can be used
    as a decorator."""
    _BEFORE_FORK.append(fill)
    return fill


def share_back(table: dict[Any, Any], name: str) -> dict[Any, Any]:
    """Register a process-wide, add-only ``table`` as ``name``
    (``module.path:attribute``, where it is defined): the entries a forked
    child of :func:`fork_map` adds to it are added to the parent's. Returns
    the table, so a module can register it where it defines it."""
    _SHARED_BACK[name] = table
    return table


def _shared_table(name: str) -> Optional[dict[Any, Any]]:
    """The table registered as ``name``, importing its module if this
    process has not yet (its import registers it); ``None`` if it does not."""
    if name not in _SHARED_BACK:
        try:
            importlib.import_module(name.partition(":")[0])
        except ImportError:  # pragma: no cover - the child imported it
            return None
    return _SHARED_BACK.get(name)


def available_cpus() -> int:
    """The CPUs this process may run on (its affinity mask where the
    platform has one), at least 1."""
    try:
        return max(1, len(os.sched_getaffinity(0)))
    except AttributeError:  # pragma: no cover - no affinity mask (macOS)
        return max(1, os.cpu_count() or 1)


def worker_count(items: int) -> int:
    """How many forked workers to share ``items`` items among; 1 for none.

    ``HYPERGUMBO_ANALYZER_WORKERS`` sets the number (``0`` or ``1``: run
    serially); without it, Linux uses one worker per available CPU, at most
    :data:`DEFAULT_MAX_WORKERS`, and other platforms one. Never more than
    leaves each worker :data:`MIN_ITEMS_PER_WORKER` items, and 1 wherever
    ``os.fork`` does not exist. A value that is not a whole number is refused
    (``ValueError``) rather than read as some default.
    """
    if not hasattr(os, "fork"):  # pragma: no cover - Windows
        return 1
    raw = os.environ.get("HYPERGUMBO_ANALYZER_WORKERS", "").strip()
    if raw:
        try:
            wanted = int(raw)
        except ValueError:
            raise ValueError(
                f"HYPERGUMBO_ANALYZER_WORKERS={raw!r}: give a whole number "
                f"of workers (0 or 1 to run serially)."
            ) from None
    elif sys.platform.startswith("linux"):
        wanted = min(available_cpus(), DEFAULT_MAX_WORKERS)
    else:  # pragma: no cover - the suite runs on Linux
        wanted = 1
    return max(1, min(wanted, items // MIN_ITEMS_PER_WORKER))


def fork_map(work: Callable[[int], Any], n: int) -> list[Optional[Any]]:
    """``[work(0), ..., work(n - 1)]``, each computed in a forked child.

    ``None`` stands for a child that raised, died or returned something the
    parent could not unpickle; ``work``'s own results must not be ``None``
    for the two to be told apart.
    """
    for fill in _BEFORE_FORK:
        fill()
    readers: list[int] = []
    pids: list[int] = []
    gc.freeze()
    try:
        for index in range(n):
            read_end, write_end = os.pipe()
            pid = os.fork()
            if pid == 0:  # pragma: no cover - the child; its lines run in a fork
                os.close(read_end)
                _child(work, index, write_end)
            os.close(write_end)
            readers.append(read_end)
            pids.append(pid)
    finally:
        gc.unfreeze()
    data = _read_all(readers)
    results: list[Optional[Any]] = []
    for pid, raw in zip(pids, data, strict=True):
        _, status = os.waitpid(pid, 0)
        results.append(_result(raw) if os.waitstatus_to_exitcode(status) == 0 else None)
    stats["workers"] += n
    stats["failed"] += sum(result is None for result in results)
    return results


def _child(work: Callable[[int], Any], index: int, write_end: int) -> None:  # pragma: no cover - runs in a fork
    """Run ``work(index)`` in a forked child, send the pickled result and exit."""
    code = 0
    marks = {name: len(table) for name, table in _SHARED_BACK.items()}
    try:
        result = work(index)
        added = {
            name: entries
            for name, table in _SHARED_BACK.items()
            if (entries := list(itertools.islice(table.items(), marks.get(name, 0), None)))
        }
        payload = pickle.dumps((result, added), protocol=pickle.HIGHEST_PROTOCOL)
    except BaseException as exc:  # the parent redoes the work
        sys.stderr.write(f"hypergumbo: worker {index} failed ({type(exc).__name__}: {exc}); "
                         f"its share runs in the main process\n")
        payload, code = b"", 1
    try:
        view = memoryview(payload)
        while view:
            view = view[worker_pipe_write(write_end, view):]
        os.close(write_end)
    finally:
        os._exit(code)


def _read_all(readers: list[int]) -> list[bytes]:
    """Every pipe in ``readers`` read to its end, in the order given."""
    chunks: dict[int, list[bytes]] = {fd: [] for fd in readers}
    with selectors.DefaultSelector() as selector:
        for fd in readers:
            selector.register(fd, selectors.EVENT_READ)
        open_fds = len(readers)
        while open_fds:
            for key, _ in selector.select():
                block = os.read(key.fd, 1 << 20)
                if block:
                    chunks[key.fd].append(block)
                else:
                    selector.unregister(key.fd)
                    os.close(key.fd)
                    open_fds -= 1
    return [b"".join(chunks[fd]) for fd in readers]


def _result(raw: bytes) -> Optional[Any]:
    """The child's result, ``None`` for an empty or broken payload; the
    entries it added to the shared-back tables join the parent's."""
    if not raw:
        return None
    try:
        result, added = pickle.loads(raw)  # noqa: S301 - written by our own child  # nosec B301
    except Exception:  # pragma: no cover - a child killed mid-write
        return None
    for name, entries in added.items():
        table = _shared_table(name)
        if table is None:  # pragma: no cover - the child imported it
            continue
        for key, value in entries:
            table.setdefault(key, value)
    return result
