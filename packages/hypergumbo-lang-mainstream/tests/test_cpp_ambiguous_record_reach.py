# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
"""cpp: an ambiguous overload record reaches every candidate it admitted (WI-rosog).

A call whose argument count several same-named definitions take is one edge,
to a pick no declared fact chose, marked ``resolution_quality='ambiguous'``.
The call runs one of them. Read as the edge alone, a candidate the call
really runs (here the ``Manager*`` template, which a ``Manager*`` argument
selects) read as dead because the pick was the other one. The record now
lists every admitted candidate (``meta["overload_candidates"]``) and
``dead-code-maybe`` reaches each from the caller.

Reduced from sherpa-onnx keyword-spotter-transducer-impl.h: the constructor
at line 88 calls ``InitKeywords(mgr)`` with a ``Manager*``; the template
``InitKeywords(Manager *)`` at line 319 has no other caller.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import cmd_dead_code_maybe, run_behavior_map

SOURCE = """\
#include <istream>
#include <sstream>
struct Manager {};
struct Kws {
  explicit Kws(Manager *mgr) { InitKeywords(mgr); }
  void InitKeywords(std::istream &is) {}
  template <typename M>
  void InitKeywords(M *mgr) { std::istringstream is; Clear(); InitKeywords(is); }
  void Clear() {}
  void Clear(int keep) {}
  void Reset(int a, int b) {}
};
int main() { Manager m; Kws k(&m); return 0; }
"""


def _map(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "kws.cpp").write_text(SOURCE)
    out = tmp_path / "hg.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    return out, json.loads(out.read_text())


def _dead(out: Path, capsys: pytest.CaptureFixture[str]) -> set[tuple[str, int]]:
    capsys.readouterr()
    args = argparse.Namespace(
        path=str(out.parent / "repo"), input=str(out), format="json",
        seeds="entrypoints", min_confidence=0.0,
    )
    assert cmd_dead_code_maybe(args) == 0
    return {
        (c["name"], c["span"]["start_line"])
        for c in json.loads(capsys.readouterr().out)["dead_candidates"]
    }


def test_the_record_lists_every_candidate_it_admitted(tmp_path: Path) -> None:
    _out, bm = _map(tmp_path)
    nodes = {n["id"]: n for n in bm["nodes"]}
    record = [
        e for e in bm["edges"]
        if e["type"] == "calls" and e.get("line") == 5
        and (e.get("meta") or {}).get("resolution_quality") == "ambiguous"
    ]
    assert len(record) == 1
    candidates = record[0]["meta"]["overload_candidates"]
    assert [nodes[c]["span"]["start_line"] for c in candidates] == [6, 8]
    assert record[0]["dst"] in candidates
    # Control: a call the count decides (``Clear()``) is no record and lists
    # no candidates.
    clear = [
        e for e in bm["edges"]
        if e["type"] == "calls" and e.get("line") == 8
        and nodes.get(e["dst"], {}).get("name") == "Kws::Clear"
    ]
    assert len(clear) == 1
    assert "overload_candidates" not in (clear[0].get("meta") or {})


def test_every_candidate_of_a_reached_record_is_reached(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    out, bm = _map(tmp_path)
    assert {("Kws::InitKeywords", 6), ("Kws::InitKeywords", 8)} <= {
        (n["name"], n["span"]["start_line"]) for n in bm["nodes"]
    }
    dead = _dead(out, capsys)
    # The template the constructor's ``Manager*`` call runs is reached.
    assert ("Kws::InitKeywords", 8) not in dead
    assert ("Kws::InitKeywords", 6) not in dead
    # Control: the overload of ``Clear`` the count excluded, and a method
    # nothing calls, stay candidates.
    assert ("Kws::Clear", 10) in dead
    assert ("Kws::Reset", 11) in dead


DELEGATING = """\
#include <istream>
#include <sstream>
#include <string>
struct Lex {
  void Init(const std::string &s) { std::istringstream is(s); Init(is); }
  void Init(std::istream &is) {}
  void Load(const std::string &s) { Load(s.size()); }
  void Load(std::size_t n) {}
  void Load(const char *p) {}
  int Depth(int n) { return n ? Depth(n - 1) : 0; }
};
int main() { Lex l; l.Init("x"); l.Load("y"); return l.Depth(2); }
"""


def test_an_overload_calling_its_own_name_reaches_a_sibling(tmp_path: Path) -> None:
    """The call is left out of its own choice when another definition takes
    it (ADR-0064's ``best_by_arity`` rule): a pick that is the caller is a
    self-loop the map drops, with the record's candidates."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "lex.cpp").write_text(DELEGATING)
    out = tmp_path / "hg.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    bm = json.loads(out.read_text())
    nodes = {n["id"]: n for n in bm["nodes"]}

    def at(line: int) -> list[tuple[int, Any]]:
        return sorted(
            (nodes[e["dst"]]["span"]["start_line"],
             (e.get("meta") or {}).get("overload_candidates"))
            for e in bm["edges"]
            if e["type"] == "calls" and e.get("line") == line
            and nodes.get(e["dst"], {}).get("kind") == "method"
            and nodes[e["src"]]["span"]["start_line"] == line
        )

    # Two take ``Init(is)``; without the caller one remains: decided.
    assert at(5) == [(6, None)]
    # Three take ``Load(n)``; without the caller two remain: a record of
    # those two.
    (pick, candidates), = at(7)
    assert pick == 8
    assert [nodes[c]["span"]["start_line"] for c in candidates] == [8, 9]
    # Control: a recursive function with no sibling stays a self-call (the
    # map drops it).
    assert at(10) == []
