# SPDX-License-Identifier: AGPL-3.0-or-later
"""A forked worker never hangs on an import another thread had in flight.

``fork_map`` forks while the analyzer thread pool runs. A thread part-way
through importing a module holds that module's import lock, and a child
inherits it held by a thread that does not exist there: the child's first
import of the module blocks forever, and the parent, reading the child's
pipe, waits with it. Seen on a Firefox slice (a Rust worker stuck importing
``hypergumbo_core.confidence`` from ``Edge.create``).

Two defences, each tested here with a thread that is mid-import at the fork
and a child that imports the same module:

- ``fork_map`` forks only when no other thread holds a module import lock
  (``_import_safe_fork``), so the child finds the import finished;
- a worker whose CPU time stops advancing is killed, and its slot is
  ``None``, so the caller runs its share itself (``_read_all``'s watchdog).
"""

from __future__ import annotations

import importlib
import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from hypergumbo_core import forked_workers


def _slow_module(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seconds: float) -> str:
    name = f"hg_slow_import_{os.getpid()}_{time.monotonic_ns()}"
    (tmp_path / f"{name}.py").write_text(
        f"import time\ntime.sleep({seconds})\nVALUE = 7\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.invalidate_caches()
    return name


@pytest.fixture(autouse=True)
def _no_setup_before_the_fork(monkeypatch: pytest.MonkeyPatch) -> None:
    # fork_map fills process-wide memos before it forks (the language catalog
    # takes seconds), long enough for the import under test to finish first.
    monkeypatch.setattr(forked_workers, "_BEFORE_FORK", [])


def _start_import_and_wait_until_locked(name: str) -> threading.Thread:
    """Start importing ``name`` on another thread; return once its module
    lock is held, so a fork made now happens mid-import."""
    thread = threading.Thread(target=importlib.import_module, args=(name,))
    thread.start()
    deadline = time.monotonic() + 10
    while not forked_workers._other_thread_importing():
        assert time.monotonic() < deadline, "the import never took its lock"
        time.sleep(0.001)
    return thread


def _import_value(name: str) -> int:
    return int(importlib.import_module(name).VALUE)


def test_a_fork_waits_for_an_import_another_thread_has_in_flight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    name = _slow_module(tmp_path, monkeypatch, 1.0)
    monkeypatch.setenv("HYPERGUMBO_WORKER_STALL_SECONDS", "20")
    thread = _start_import_and_wait_until_locked(name)
    try:
        assert forked_workers.fork_map(lambda _i: _import_value(name), 2) == [7, 7]
    finally:
        thread.join()
        sys.modules.pop(name, None)


def test_a_worker_stuck_without_cpu_progress_is_killed_and_its_slot_is_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str],
) -> None:
    # A plain fork mid-import: the child blocks on the inherited lock. The
    # watchdog sees its CPU time stand still, kills it, and the caller would
    # run its share itself.
    name = _slow_module(tmp_path, monkeypatch, 1.0)
    monkeypatch.setenv("HYPERGUMBO_WORKER_STALL_SECONDS", "1")
    monkeypatch.setattr(forked_workers, "_import_safe_fork", os.fork)
    thread = _start_import_and_wait_until_locked(name)
    try:
        started = time.monotonic()
        assert forked_workers.fork_map(lambda _i: _import_value(name), 1) == [None]
        assert time.monotonic() - started < 30
    finally:
        thread.join()
        sys.modules.pop(name, None)
    assert "made no progress" in capfd.readouterr().err


def test_a_busy_worker_is_not_killed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HYPERGUMBO_WORKER_STALL_SECONDS", "1")

    def spin(_index: int) -> int:
        end = time.monotonic() + 2.5
        count = 0
        while time.monotonic() < end:
            count += 1
        return 1

    assert forked_workers.fork_map(spin, 1) == [1]


def test_the_import_check_sees_only_other_threads() -> None:
    held = SimpleNamespace(owner=threading.get_ident() + 1)
    mine = SimpleNamespace(owner=threading.get_ident())
    free = SimpleNamespace(owner=None)
    assert forked_workers._other_thread_importing({"a": lambda: held})
    assert not forked_workers._other_thread_importing(
        {"a": lambda: mine, "b": lambda: free, "c": lambda: None})


def test_a_python_without_the_import_internals_forks_plainly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(forked_workers, "_MODULE_LOCKS", None)
    assert not forked_workers._other_thread_importing()


def test_a_fork_does_not_wait_forever_for_an_import(monkeypatch: pytest.MonkeyPatch) -> None:
    # An import that never ends (or one waiting on something the forking
    # thread holds) must not stop the run: past the limit the fork goes
    # ahead, and the watchdog is what answers a child that then blocks.
    monkeypatch.setattr(forked_workers, "_other_thread_importing", lambda *_: True)
    monkeypatch.setattr(forked_workers, "_IMPORT_WAIT_SECONDS", 0.05)
    forks: list[int] = []
    monkeypatch.setattr(forked_workers.os, "fork", lambda: forks.append(1) or 12345)
    assert forked_workers._import_safe_fork() == 12345
    assert forks == [1]


def test_cpu_time_of_a_process_that_is_gone_is_none() -> None:
    assert forked_workers._cpu_ticks(os.getpid()) is not None
    assert forked_workers._cpu_ticks(2**22 + 12345) is None


def test_a_bad_stall_setting_refuses_before_any_fork(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HYPERGUMBO_WORKER_STALL_SECONDS", "soon")
    monkeypatch.setattr(forked_workers, "_import_safe_fork", lambda: pytest.fail("forked"))
    with pytest.raises(ValueError, match="HYPERGUMBO_WORKER_STALL_SECONDS"):
        forked_workers.fork_map(lambda i: i, 1)


def test_the_stall_limit_follows_the_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HYPERGUMBO_WORKER_STALL_SECONDS", raising=False)
    assert forked_workers._stall_seconds() == forked_workers.DEFAULT_STALL_SECONDS
    monkeypatch.setenv("HYPERGUMBO_WORKER_STALL_SECONDS", "0")
    assert forked_workers._stall_seconds() is None
    monkeypatch.setenv("HYPERGUMBO_WORKER_STALL_SECONDS", "2.5")
    assert forked_workers._stall_seconds() == 2.5
    monkeypatch.setenv("HYPERGUMBO_WORKER_STALL_SECONDS", "soon")
    with pytest.raises(ValueError, match="HYPERGUMBO_WORKER_STALL_SECONDS"):
        forked_workers._stall_seconds()
