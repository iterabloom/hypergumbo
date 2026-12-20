# SPDX-License-Identifier: AGPL-3.0-or-later
"""The C++ analyzer gives the same output with its passes run in forked
workers as in one process: the Pass-1 state each worker sends back
(``CppPass1State``: prototypes, forward declarations, template declarations,
namespaces, constructed parts, respellings) merges in file order into what a
serial run builds, and each file's Pass-2 effects (import table, dispatch
tables) come back in file order too."""
from __future__ import annotations

import json
import pickle
from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
from hypergumbo_lang_mainstream.cpp import CppAnalyzer, _CppTemplateMembers

FILES = {
    "a/shapes.h": """
        #pragma once
        namespace geo {
        struct Point { int x; int y; };
        class Shape;
        template <typename T> struct Box { T value; T get() const { return value; } };
        int area(int w, int h = 1);
        }
    """,
    "a/shapes.cpp": """
        #include "shapes.h"
        namespace geo {
        int area(int w, int h) { return w * h; }
        struct Square : Point { Square() : Point() {} int side; };
        }
    """,
    "b/use.h": """
        #pragma once
        #include "../a/shapes.h"
        namespace app { using geo::Point; int run(Point p); }
    """,
    "b/use.cpp": """
        #include "use.h"
        using namespace geo;
        namespace app {
        static int calls = 0;
        static int helper(int v) { return area(v, v); }
        int run(Point p) { Box<int> b{p.x}; return helper(b.get()); }
        }
    """,
    "c/table.cpp": """
        static int one() { return 1; }
        static int two() { return 2; }
        struct Entry { const char* name; int (*fn)(); };
        static Entry table[] = { {"one", one}, {"two", two} };
        int dispatch(int i) { return table[i].fn(); }
    """,
    "c/twins.h": """
        #pragma once
        #ifdef A
        struct Twin { Twin() : a(1) {} int a; };
        #else
        struct Twin { Twin() : b(2) {} long b; };
        #endif
    """,
    "c/twins.cpp": """
        #include "twins.h"
        Twin make() { return Twin(); }
    """,
    "d/alias.h": """
        #pragma once
        #include <vector>
        template <typename T> using Vec = std::vector<T>;
        typedef int Count;
        template <typename T> T first(const Vec<T>& v) { return v[0]; }
    """,
    "d/alias.cpp": """
        #include "alias.h"
        int total(const Vec<int>& v) { Count c = first(v); return c; }
        void later(geo::Shape* s);
    """,
    "e/main.cpp": """
        #include "../b/use.h"
        #include "../c/table.cpp"
        int main() { app::run({1, 2}); return dispatch(0); }
    """,
}


def _repo(tmp_path: Path) -> Path:
    for rel, text in FILES.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return tmp_path


def _output(result) -> tuple[list[str], list[str], dict, list]:
    run_id = result.run.execution_id

    def canon(item) -> str:
        return json.dumps(item.to_dict(), sort_keys=True, default=str).replace(run_id, "RUN")

    return (
        [canon(s) for s in result.symbols],
        [canon(e) for e in result.edges],
        {k: repr(v) for k, v in (result.import_scopes or {}).items()},
        list(result.run.failed_files),
    )


@pytest.fixture
def every_file_a_share(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    return monkeypatch


def test_forked_passes_give_the_serial_output(tmp_path: Path, every_file_a_share) -> None:
    repo = _repo(tmp_path)
    every_file_a_share.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    serial = _output(CppAnalyzer().analyze(repo))
    for workers in ("2", "4"):
        every_file_a_share.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        assert _output(CppAnalyzer().analyze(repo)) == serial
    assert serial[1], "the fixture draws edges"
    assert any('"table"' in s for s in serial[0]), "and a dispatch-table symbol"


def test_pass_1_state_of_two_shares_merges_into_one_run(tmp_path: Path) -> None:
    """The state of two runs of files, sent through pickle as a worker's is
    and merged in file order, equals the state of one run over all of them."""
    from hypergumbo_core.ir import AnalysisRun

    repo = _repo(tmp_path)
    names = sorted(FILES)
    analyzer = CppAnalyzer()
    parser = analyzer._create_parser()
    run = AnalysisRun.create(pass_id="cpp", version="t")

    def read(rels: list[str]):
        state = analyzer.fresh_pass1_state()
        for rel in rels:
            source, tree = analyzer.parse_source(parser, (repo / rel).read_bytes())
            analyzer.extract_symbols_from_file(tree, source, repo / rel, rel, run)
        return state

    whole = read(names)
    shares = [
        pickle.loads(pickle.dumps(read(part)))  # noqa: S301 - our own bytes
        for part in (names[:4], names[4:7], names[7:])
    ]
    merged = analyzer.fresh_pass1_state()
    for share in shares:
        analyzer.merge_pass1_state(share)
    assert merged.templates._possible == {}
    assert list(merged.prototypes.items()) == list(whole.prototypes.items())
    assert [s.id for s in merged.forward_classes] == [s.id for s in whole.forward_classes]
    assert merged.namespaces == whole.namespaces
    assert merged.constructed_parts == whole.constructed_parts
    assert None in whole.constructed_parts.values(), "the twins disagree"
    assert merged.respelled == whole.respelled
    assert {k: [s.id for _q, s in v] for k, v in merged.templates._methods.items()} == {
        k: [s.id for _q, s in v] for k, v in whole.templates._methods.items()}
    assert {k: s.id for k, s in merged.templates._functions.items()} == {
        k: s.id for k, s in whole.templates._functions.items()}
    # Sets compare as sets: no reader iterates one where order shows (a
    # lookup, or a set built from one that is used only when it holds one
    # name). Dicts and lists keep their order.
    for name in whole.templates.declared._declaration_names():
        mine = getattr(merged.templates.declared, name)
        theirs = getattr(whole.templates.declared, name)
        if isinstance(theirs, set):
            assert mine == theirs, name
        elif isinstance(theirs, dict):
            # Keys by repr: a ClassRecord compares by identity.
            assert [repr(k) for k in mine] == [repr(k) for k in theirs], name
            for (_, value), mine_value in zip(theirs.items(), mine.values(), strict=True):
                assert (mine_value == value if isinstance(value, set)
                        else repr(mine_value) == repr(value)), name
        else:
            assert repr(mine) == repr(theirs), name


def test_merging_skips_state_the_run_does_not_keep() -> None:
    """Outside ``analyze()`` the run keeps no state; merging adds to none."""
    analyzer = CppAnalyzer()
    state = CppAnalyzer().fresh_pass1_state()
    state.prototypes["f"] = [[]]
    analyzer.merge_pass1_state(state)
    assert analyzer._prototypes is None and analyzer._templates is None
