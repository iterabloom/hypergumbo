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
language catalog that ``Edge.create`` reads loads every analyzer and linker
module, which is slow. Filled in a child, such a memo is lost with it, and
every child of every fork pays for it again. A module registers the function
that fills it with :func:`before_fork`, and :func:`fork_map` calls each one in
the parent before it forks, so the children inherit the memo filled.

Forking a process that runs other threads
-----------------------------------------
The analyzers of one run share a thread pool, so the fork happens while
other threads run. A child has only the forking thread, and a lock another
thread held at the fork stays held in the child forever. The locks a child
can meet, and how each is handled:

- the YAML parse memo of ``yaml_catalogs`` and the run-status line of
  ``run_status``: made new in the child by ``os.register_at_fork`` hooks in
  their own modules; logging does the same for its handlers;
- CPython's global import lock: CPython makes it new in the child;
- the lock of each module being imported (``importlib._bootstrap``'s
  ``_ModuleLock``): CPython does NOT make these new. A thread part-way
  through importing a module at the fork leaves that module's lock held in
  the child, and the child's first import of the module blocks forever.
  Analyzer code imports inside functions (``Edge.create`` imports
  ``confidence``; tree-sitter bindings load on first use), so this is not a
  corner case. :func:`_import_safe_fork` therefore forks only while no other
  thread holds a module lock: it holds the global import lock, which a
  thread needs to look up a module's lock, so no thread can begin an import
  between the check and the fork. One gap stays open: a thread that looked
  its lock up before the check, and had not yet taken it, can take it before
  the fork; the stall watch below then answers a child that blocks on it.
  It reads CPython private names; where they are missing it forks plainly.
  It waits at most :data:`_IMPORT_WAIT_SECONDS`, since an import that waits
  on something the forking thread holds would otherwise never end.

A worker that stops making progress
-----------------------------------
Whatever a child blocks on, the parent must not wait for it forever.
:func:`_read_all` watches each child's CPU time (``/proc/<pid>/stat``)
while it waits; a child whose CPU time has not moved for
``HYPERGUMBO_WORKER_STALL_SECONDS`` (default :data:`DEFAULT_STALL_SECONDS`;
``0`` turns the watch off) and that has sent nothing in that time is killed.
Its slot is ``None``, so the caller runs its share itself, as for a child
that died. CPU time standing still, not elapsed time, is the signal: a slow
worker that computes is never stopped. Where ``/proc`` does not exist the
watch cannot read CPU time and stops no one.

Where it is used
----------------
Only on Linux by default, where ``fork`` is the platform's own way to start
a process; elsewhere (macOS forbids much in a forked child of a threaded
process, Windows has no fork) the work runs serially unless
``HYPERGUMBO_ANALYZER_WORKERS`` asks for workers. See :func:`worker_count`.

Both settings are read when an analyzer pass forks, and that read raises on
a value that is not a number; inside a pass the error would only crash that
pass, and the run would finish at exit 0 without it. So the CLI calls
:func:`check_settings` before a command analyses anything, and a bad value
stops the command with exit 2.
"""
from __future__ import annotations

import gc
import importlib
import itertools
import os
import pickle  # nosec B403 - unpickles only our own forked children's output
import selectors
import signal
import sys
import threading
import time
import warnings
from typing import Any, Callable, Mapping, Optional

try:
    import _imp
    from importlib import _bootstrap as _importlib_bootstrap

    #: CPython's table of per-module import locks (name -> weak reference);
    #: ``None`` where this Python has none, and :func:`_import_safe_fork`
    #: then forks plainly.
    _MODULE_LOCKS: Optional[Mapping[str, Callable[[], Any]]] = vars(
        _importlib_bootstrap)["_module_locks"]
except (ImportError, KeyError):  # pragma: no cover - not CPython
    _imp = None  # type: ignore[assignment]
    _MODULE_LOCKS = None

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

#: The longest :func:`_import_safe_fork` waits for other threads' imports
#: to end before it forks anyway (the stall watch then answers a child that
#: blocks).
_IMPORT_WAIT_SECONDS = 30.0

#: How long a child's CPU time may stand still, with nothing sent, before
#: :func:`_read_all` stops it, when ``HYPERGUMBO_WORKER_STALL_SECONDS`` does
#: not say.
DEFAULT_STALL_SECONDS = 120.0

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
    requested = _requested_workers()
    if requested is not None:
        wanted = requested
    elif sys.platform.startswith("linux"):
        wanted = min(available_cpus(), DEFAULT_MAX_WORKERS)
    else:  # pragma: no cover - the suite runs on Linux
        wanted = 1
    return max(1, min(wanted, items // MIN_ITEMS_PER_WORKER))


def _requested_workers() -> Optional[int]:
    """``HYPERGUMBO_ANALYZER_WORKERS`` as a number, ``None`` when unset. A
    value that is not a whole number is refused (``ValueError``)."""
    raw = os.environ.get("HYPERGUMBO_ANALYZER_WORKERS", "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        raise ValueError(
            f"HYPERGUMBO_ANALYZER_WORKERS={raw!r}: give a whole number "
            f"of workers (0 or 1 to run serially)."
        ) from None


def check_settings() -> None:
    """Read both worker settings now; ``ValueError`` names a bad one.

    The CLI calls this before a command analyses anything. A bad value first
    read inside a pass raises where the per-pass crash handling catches it:
    the pass is recorded as crashed and the run finishes at exit 0 with
    every language big enough to fork missing.
    """
    _requested_workers()
    _stall_seconds()


def fork_map(work: Callable[[int], Any], n: int) -> list[Optional[Any]]:
    """``[work(0), ..., work(n - 1)]``, each computed in a forked child.

    ``None`` stands for a child that raised, died or returned something the
    parent could not unpickle; ``work``'s own results must not be ``None``
    for the two to be told apart.
    """
    # Read before any fork: a bad value must refuse the run, not strand
    # children already started.
    stall = _stall_seconds()
    for fill in _BEFORE_FORK:
        fill()
    readers: list[int] = []
    pids: list[int] = []
    gc.freeze()
    try:
        for index in range(n):
            read_end, write_end = os.pipe()
            pid = _import_safe_fork()
            if pid == 0:  # pragma: no cover - the child; its lines run in a fork
                os.close(read_end)
                _child(work, index, write_end)
            os.close(write_end)
            readers.append(read_end)
            pids.append(pid)
    finally:
        gc.unfreeze()
    data = _read_all(readers, pids, stall)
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


def _other_thread_importing(
    locks: Optional[Mapping[str, Callable[[], Any]]] = None,
) -> bool:
    """Whether a thread other than this one holds a module import lock.

    ``locks`` is CPython's table of them (name -> weak reference), read from
    ``importlib._bootstrap`` when not given; ``False`` where there is none.
    """
    if locks is None:
        locks = _MODULE_LOCKS
    if locks is None:
        return False
    me = threading.get_ident()
    for ref in list(locks.values()):
        lock = ref()
        if lock is not None and getattr(lock, "owner", None) not in (None, me):
            return True
    return False


def _import_safe_fork() -> int:
    """``os.fork()``, made while no other thread is part-way through an import.

    Looking up a module's lock needs CPython's global import lock, so while
    this thread holds that one no other thread can begin an import; the check
    and the fork happen under it, and ``os.fork`` makes the global lock new in
    the child. (A thread between looking its lock up and taking it is not
    seen: the module docstring says what answers that.)
    An import in flight is waited for, at most :data:`_IMPORT_WAIT_SECONDS`.
    """
    deadline = time.monotonic() + _IMPORT_WAIT_SECONDS
    while True:
        if _imp is not None:
            _imp.acquire_lock()
        try:
            if not _other_thread_importing() or time.monotonic() >= deadline:
                return os.fork()
        finally:
            if _imp is not None:
                _imp.release_lock()
        time.sleep(0.005)


def _stall_seconds() -> Optional[float]:
    """How long a child's CPU time may stand still before it is stopped;
    ``None`` when ``HYPERGUMBO_WORKER_STALL_SECONDS`` is ``0`` (no watch).
    A value that is not a number is refused rather than read as a default."""
    raw = os.environ.get("HYPERGUMBO_WORKER_STALL_SECONDS", "").strip()
    if not raw:
        return DEFAULT_STALL_SECONDS
    try:
        seconds = float(raw)
    except ValueError:
        raise ValueError(
            f"HYPERGUMBO_WORKER_STALL_SECONDS={raw!r}: give a number of "
            f"seconds (0 turns the watch off)."
        ) from None
    return seconds if seconds > 0 else None


def _cpu_ticks(pid: int) -> Optional[int]:
    """User plus system CPU time of process ``pid`` in clock ticks, from
    ``/proc``; ``None`` where it cannot be read (no such process, no
    ``/proc``)."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as handle:
            fields = handle.read().rpartition(b")")[2].split()
        return int(fields[11]) + int(fields[12])
    except (OSError, ValueError, IndexError):
        return None


def _read_all(
    readers: list[int], pids: Optional[list[int]] = None,
    stall: Optional[float] = None,
) -> list[bytes]:
    """Every pipe in ``readers`` read to its end, in the order given.

    With ``pids`` (the child writing each pipe) and a ``stall`` limit in
    seconds, a child whose CPU time stands still that long while it sends
    nothing is killed, its pipe closed and its bytes dropped, so its slot
    reads as a failed worker.
    """
    chunks: dict[int, list[bytes]] = {fd: [] for fd in readers}
    if not pids:
        stall = None
    pid_of = dict(zip(readers, pids or [], strict=False))
    # fd -> (the CPU ticks last seen, when they last moved or data came)
    progress = {fd: (_cpu_ticks(pid), time.monotonic()) for fd, pid in pid_of.items()}
    poll = None if stall is None else min(1.0, stall / 4)
    with selectors.DefaultSelector() as selector:
        for fd in readers:
            selector.register(fd, selectors.EVENT_READ)
        open_fds = set(readers)
        while open_fds:
            for key, _ in selector.select(poll):
                block = os.read(key.fd, 1 << 20)
                if block:
                    chunks[key.fd].append(block)
                    if key.fd in progress:
                        progress[key.fd] = (progress[key.fd][0], time.monotonic())
                else:
                    selector.unregister(key.fd)
                    os.close(key.fd)
                    open_fds.discard(key.fd)
            if stall is None:
                continue
            now = time.monotonic()
            for fd in sorted(open_fds):
                ticks = _cpu_ticks(pid_of[fd])
                seen, since = progress[fd]
                if ticks is None or ticks != seen:
                    progress[fd] = (ticks, now)
                elif now - since >= stall:
                    sys.stderr.write(
                        f"hypergumbo: worker {readers.index(fd)} made no progress "
                        f"for {stall:g} s (its CPU time stood still); stopped, its "
                        f"share runs in the main process\n")
                    os.kill(pid_of[fd], signal.SIGKILL)
                    selector.unregister(fd)
                    os.close(fd)
                    open_fds.discard(fd)
                    chunks[fd] = []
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
