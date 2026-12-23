# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/discovery.py
"""``run_memo``: a fact computed once per analysis run, shared by analyzers.

Several analyzers of one run ask the same question of the same file (which
analyzer owns a ``.h``: C, C++ and ObjC each read every header to decide).
The run's FileIndex lives exactly as long as the run, so a fact kept on it is
shared by the run's analyzers and gone with the run; with no index installed
(a direct analyzer call) nothing is kept.
"""

from __future__ import annotations

from pathlib import Path

from hypergumbo_core.discovery import FileIndex, run_memo, set_file_index


def test_a_fact_is_computed_once_per_index(tmp_path: Path) -> None:
    (tmp_path / "a.h").write_text("int x;\n")
    calls: list[str] = []

    def compute() -> int:
        calls.append("x")
        return len(calls)

    set_file_index(FileIndex.build(tmp_path))
    try:
        assert run_memo(tmp_path / "a.h", ("k", 1), compute) == 1
        assert run_memo(tmp_path / "a.h", ("k", 1), compute) == 1
        assert run_memo(tmp_path / "a.h", ("k", 2), compute) == 2
        set_file_index(FileIndex.build(tmp_path))  # the next run: nothing carried over
        assert run_memo(tmp_path / "a.h", ("k", 1), compute) == 3
    finally:
        set_file_index(None)


def test_without_an_index_covering_the_path_nothing_is_kept(tmp_path: Path) -> None:
    (tmp_path / "inside").mkdir()
    (tmp_path / "outside").mkdir()
    counter = iter(range(10))
    set_file_index(None)
    assert run_memo(tmp_path, "k", lambda: next(counter)) == 0
    assert run_memo(tmp_path, "k", lambda: next(counter)) == 1
    set_file_index(FileIndex.build(tmp_path / "inside"))
    try:
        assert run_memo(tmp_path / "outside", "k", lambda: next(counter)) == 2
        assert run_memo(tmp_path / "outside", "k", lambda: next(counter)) == 3
    finally:
        set_file_index(None)
