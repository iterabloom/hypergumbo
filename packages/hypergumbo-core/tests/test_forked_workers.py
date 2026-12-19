# SPDX-License-Identifier: AGPL-3.0-or-later
"""``forked_workers``: results come back in the order of the work, a worker
that fails gives ``None`` for its share, and the worker count follows
``HYPERGUMBO_ANALYZER_WORKERS``, the CPUs and the amount of work."""
from __future__ import annotations

import os
import sys

import pytest

from hypergumbo_core import forked_workers
from hypergumbo_core.forked_workers import (
    MIN_ITEMS_PER_WORKER,
    available_cpus,
    fork_map,
    worker_count,
)


def test_results_come_back_in_work_order() -> None:
    assert fork_map(lambda i: {"share": i}, 3) == [{"share": i} for i in range(3)]
    pids = fork_map(lambda i: os.getpid(), 3)
    assert os.getpid() not in pids and len(set(pids)) == 3


def test_a_large_result_is_read_whole() -> None:
    """More than a pipe holds, from several children at once."""
    big = fork_map(lambda i: bytes([i]) * (3 << 20), 3)
    assert [len(b) for b in big] == [3 << 20] * 3
    assert [b[:1] for b in big] == [b"\x00", b"\x01", b"\x02"]


def test_a_worker_that_raises_gives_none(capfd: pytest.CaptureFixture[str]) -> None:
    def work(i: int) -> int:
        if i == 1:
            raise RuntimeError("boom")
        return i * 10

    assert fork_map(work, 3) == [0, None, 20]
    assert "worker 1 failed (RuntimeError: boom)" in capfd.readouterr().err


def test_a_worker_whose_result_does_not_pickle_gives_none(capfd: pytest.CaptureFixture[str]) -> None:
    assert fork_map(lambda i: (lambda: i) if i == 0 else i, 2) == [None, 1]
    assert "worker 0 failed" in capfd.readouterr().err


def test_a_worker_that_dies_gives_none() -> None:
    def work(i: int) -> int:
        if i == 0:
            os._exit(3)
        return i

    assert fork_map(work, 2) == [None, 1]


def test_worker_count_follows_the_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    plenty = 100 * MIN_ITEMS_PER_WORKER
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "3")
    assert worker_count(plenty) == 3
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "0")
    assert worker_count(plenty) == 1
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "4")
    assert worker_count(2 * MIN_ITEMS_PER_WORKER) == 2  # no share below the minimum
    assert worker_count(MIN_ITEMS_PER_WORKER - 1) == 1
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "many")
    with pytest.raises(ValueError, match="whole number"):
        worker_count(plenty)


def test_worker_count_default_is_the_cpus_on_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HYPERGUMBO_ANALYZER_WORKERS", raising=False)
    monkeypatch.setattr(forked_workers, "available_cpus", lambda: 64)
    monkeypatch.setattr(sys, "platform", "linux")
    assert worker_count(10_000) == forked_workers.DEFAULT_MAX_WORKERS
    monkeypatch.setattr(forked_workers, "available_cpus", lambda: 3)
    assert worker_count(10_000) == 3


def test_available_cpus_is_at_least_one() -> None:
    assert available_cpus() >= 1


def test_locks_are_new_in_a_child() -> None:
    """A lock another thread held at the fork does not hold up the child."""
    from hypergumbo_core import run_status, yaml_catalogs

    with yaml_catalogs._PARSED_YAML_LOCK, run_status.STATUS._lock:
        # Held by this thread in the parent; the child must get them freely.
        got = fork_map(lambda i: (
            yaml_catalogs._PARSED_YAML_LOCK.acquire(timeout=5),
            run_status.STATUS._lock.acquire(timeout=5),
            run_status.STATUS._live,
        ), 1)
    assert got == [(True, True, False)]


def test_an_empty_payload_is_no_result() -> None:
    assert forked_workers._result(b"") is None


def test_entries_a_child_adds_to_a_shared_back_table_reach_the_parent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table = {"kept": "before the fork"}
    monkeypatch.setattr(forked_workers, "_SHARED_BACK", {})
    assert forked_workers.share_back(table, "test:table") is table

    def work(i: int) -> int:
        table[f"from-{i}"] = i
        table["kept"] = "changed in a child"  # not new: not sent back
        return i

    assert fork_map(work, 2) == [0, 1]
    assert table == {"kept": "before the fork", "from-0": 0, "from-1": 1}


def test_module_sets_made_in_a_worker_expand_in_the_parent() -> None:
    from hypergumbo_core.module_sets import expand_module_slot, module_slot

    (handle,) = fork_map(lambda i: module_slot(["forked_a.h", f"forked_b{os.getpid()}.h"]), 1)
    assert expand_module_slot(handle).startswith("forked_a.h,forked_b")


def test_a_table_a_child_registers_after_the_fork_reaches_the_parent(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    """A worker's first import of a module that registers a table: what it
    adds there is not lost, the parent imports the module to receive it."""
    module = tmp_path / "late_shared_table.py"
    module.write_text(
        "from hypergumbo_core.forked_workers import share_back\n"
        "TABLE = share_back({}, f'{__name__}:TABLE')\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(forked_workers, "_SHARED_BACK", {})
    monkeypatch.delitem(sys.modules, "late_shared_table", raising=False)

    def work(i: int) -> int:
        import late_shared_table

        late_shared_table.TABLE[f"from-{i}"] = i
        return i

    assert fork_map(work, 2) == [0, 1]
    import late_shared_table

    assert late_shared_table.TABLE == {"from-0": 0, "from-1": 1}


def test_stats_count_forked_and_failed_workers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(forked_workers, "stats", {"workers": 0, "failed": 0})

    def work(i: int) -> int:
        if i == 2:
            raise RuntimeError("boom")
        return i

    fork_map(work, 3)
    assert forked_workers.stats == {"workers": 3, "failed": 1}


def test_before_fork_fills_a_memo_once_in_the_parent(monkeypatch) -> None:
    """A registered fill runs in the parent before each fork, so the
    children see its memo filled and never fill it themselves."""
    memo: dict[str, int] = {}
    calls: list[int] = []

    def fill() -> None:
        calls.append(os.getpid())
        memo.setdefault("value", 42)

    monkeypatch.setattr(forked_workers, "_BEFORE_FORK", [])
    assert forked_workers.before_fork(fill) is fill
    results = forked_workers.fork_map(lambda index: (memo.get("value"), len(calls)), 2)
    assert results == [(42, 1), (42, 1)]
    assert calls == [os.getpid()]


def test_the_language_catalog_is_filled_before_a_fork() -> None:
    from hypergumbo_core import ir

    assert ir._known_languages_for_evidence in forked_workers._BEFORE_FORK
