# SPDX-License-Identifier: AGPL-3.0-or-later
"""The C analyzer gives the same output with its passes run in forked
workers as in one process: each worker's Pass-1 state (function facts, the
ids of ``static`` functions) merges into the run's, and each file's Pass-2
effects (its table for the linkers, its dispatch-table symbols, the
functions its library's headers export) come back in file order."""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
from hypergumbo_core.ir import Span, Symbol
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_mainstream.c import CAnalyzer, _with_file_tables

FILES = {
    "include/lib.h": """
        #define LIB_API __attribute__((visibility("default")))
        LIB_API int area(int w, int h);
        int helper(int v);
    """,
    "src/lib.c": """
        #include "../include/lib.h"
        static int twice(int v) { return v * 2; }
        int area(int w, int h) { return twice(w) * h; }
        int helper(int v) { return area(v, v); }
    """,
    "src/table.c": """
        static int one(void) { return 1; }
        static int two(void) { return 2; }
        struct entry { const char *name; int (*fn)(void); };
        static struct entry table[] = { {"one", one}, {"two", two} };
        int dispatch(int i) { return table[i].fn(); }
    """,
    "src/store.c": """
        int counter;
        void bump(int *out) { *out = counter++; }
    """,
    "app/main.c": """
        #include "../include/lib.h"
        int dispatch(int i);
        int main(void) { return helper(dispatch(0)); }
    """,
}


def _repo(tmp_path: Path) -> Path:
    for rel, text in FILES.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return tmp_path


@pytest.fixture
def every_file_a_share(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setattr(forked_workers, "stats", {"workers": 0, "failed": 0})
    return monkeypatch


def test_forked_passes_give_the_serial_output(tmp_path: Path, every_file_a_share) -> None:
    repo = _repo(tmp_path)
    every_file_a_share.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    serial = output_of(CAnalyzer().analyze(repo))
    assert forked_workers.stats["workers"] == 0
    assert any('"name": "table"' in s for s in serial["symbols"])
    assert len(serial["import_scopes"]) == len(FILES)
    for workers in ("2", "3"):
        every_file_a_share.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        assert output_of(CAnalyzer().analyze(repo)) == serial
    # Pass 1 cuts the files by size, so it may make fewer shares than workers.
    assert forked_workers.stats["workers"] >= 8 and forked_workers.stats["failed"] == 0


def test_fresh_pass1_state_is_empty_and_merges_in() -> None:
    analyzer = CAnalyzer()
    facts, statics = analyzer.fresh_pass1_state()
    assert facts == {} and statics == set()
    analyzer.merge_pass1_state(({"f": (True, 1)}, {"s"}))
    assert analyzer._function_facts == {"f": (True, 1)} and analyzer._internal_linkage == {"s"}


def _symbol(name: str, path: str) -> Symbol:
    return Symbol(id=f"c:{path}:{name}", name=name, kind="variable", language="c",
                  path=path, span=Span(1, 0, 1, 0))


def test_file_tables_go_after_their_files_own_symbols() -> None:
    a1, a2, c1 = _symbol("a1", "a.c"), _symbol("a2", "a.c"), _symbol("c1", "c.c")
    ta, tb, tc = _symbol("ta", "a.c"), _symbol("tb", "b.c"), _symbol("tc", "c.c")
    failed = _symbol("x", "failed.c")  # its Pass 2 raised: no entry, no tables
    tables = [("a.c", [ta]), ("b.c", [tb]), ("c.c", [tc])]
    got = _with_file_tables([a1, a2, failed, c1], tables)
    # b.c has tables but no symbol of its own: they come before c.c's.
    assert [s.name for s in got] == ["a1", "a2", "ta", "x", "tb", "c1", "tc"]
    assert _with_file_tables([], tables) == [ta, tb, tc]
