# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
"""cpp: a call the argument count leaves tied is unresolved, its candidates kept.

Several same-named definitions of the caller's own class (or of internal
linkage, in this file) that take a call's argument count are a tie
(ADR-0064 rulings 4 and 5): the call is an unresolved stub listing them in
``meta["candidates"]``, with the facts a C++ stub carries, and no edge to
any one of them. The call runs one of them, and ``dead-code-maybe`` reaches
each from the caller (``cli.tied_overload_hops``: the candidates are
overloads of one qualified name).

Reduced from sherpa-onnx keyword-spotter-transducer-impl.h: the constructor
at line 88 calls ``InitKeywords(mgr)`` with a ``Manager*``; the template
``InitKeywords(Manager *)`` at line 319 has no other caller; a pick of the
non-template ``InitKeywords(std::istream &)``, which a ``Manager*``
argument cannot call, would leave it dead.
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


def _calls_at(bm: dict[str, Any], line: int, src_line: int | None = None) -> list[dict[str, Any]]:
    nodes = {n["id"]: n for n in bm["nodes"]}
    return [
        e for e in bm["edges"]
        if e["type"] == "calls" and line in ((e.get("meta") or {}).get("call_lines") or [e.get("line")])
        and (src_line is None or nodes[e["src"]]["span"]["start_line"] == src_line)
    ]


def test_a_tie_is_an_unresolved_stub_with_its_candidates(tmp_path: Path) -> None:
    _out, bm = _map(tmp_path)
    nodes = {n["id"]: n for n in bm["nodes"]}
    at5 = _calls_at(bm, 5)
    # Reach first: no resolved edge picks one of the two.
    assert [e for e in at5 if e["is_resolved"]] == []
    (stub,) = at5
    meta = stub["meta"]
    assert [nodes[c]["span"]["start_line"] for c in meta["candidates"]] == [6, 8]
    assert (meta["callee_name"], meta["argument_count"], meta["enclosing_class"]) == (
        "InitKeywords", 1, "Kws",
    )
    # Control: a call the count decides (``Clear()``) is drawn and lists
    # nothing.
    clear = [
        e for e in bm["edges"]
        if e["type"] == "calls" and e.get("line") == 8
        and nodes.get(e["dst"], {}).get("name") == "Kws::Clear"
    ]
    assert len(clear) == 1 and clear[0]["is_resolved"]
    assert "candidates" not in (clear[0].get("meta") or {})
    # No C++ edge is an ambiguous record with a pick.
    for edge in bm["edges"]:
        meta = edge.get("meta") or {}
        assert "overload_candidates" not in meta
        assert meta.get("resolution_quality") != "ambiguous"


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
    it (ADR-0064's ``best_by_arity`` rule): the caller is never among a
    tie's candidates, nor a pick."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "lex.cpp").write_text(DELEGATING)
    out = tmp_path / "hg.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    bm = json.loads(out.read_text())
    nodes = {n["id"]: n for n in bm["nodes"]}

    def at(line: int, name: str) -> list[tuple[bool, Any]]:
        """(resolved, the target's start line or the candidates' start lines)
        per call of ``name`` from the definition at ``line``."""
        found = []
        for e in bm["edges"]:
            if e["type"] != "calls" or e.get("line") != line:
                continue
            if nodes[e["src"]]["span"]["start_line"] != line:
                continue
            if e["is_resolved"] and nodes[e["dst"]]["name"].endswith(f"::{name}"):
                found.append((True, nodes[e["dst"]]["span"]["start_line"]))
            elif not e["is_resolved"] and e["meta"].get("callee_name") == name:
                found.append((False, sorted(
                    nodes[c]["span"]["start_line"] for c in e["meta"].get("candidates", [])
                )))
        return sorted(found)

    # Two take ``Init(is)``; without the caller one remains: decided.
    assert at(5, "Init") == [(True, 6)]
    # Three take ``Load(n)``; without the caller two remain: a tie of those
    # two, unresolved.
    assert at(7, "Load") == [(False, [8, 9])]
    # Control: a recursive function with no sibling stays a self-call (the
    # map drops it).
    assert at(10, "Depth") == []


INTERNAL = """\
namespace {
int conv(int x) { return x; }
int conv(double x) { return 1; }
int conv() { return 0; }
}
int run() { return conv(1); }
int main() { return run(); }
"""


def test_a_tie_of_internal_functions_is_kept_by_the_linkers(tmp_path: Path) -> None:
    """Functions of an unnamed namespace only this file sees: ``conv(1)``
    takes two of them. The stub has no class; the linkers' declared-name
    step finds the same two and keeps the tie rather than bind the first.
    Control: ``run()`` has one definition and is drawn."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "conv.cpp").write_text(INTERNAL)
    out = tmp_path / "hg.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    bm = json.loads(out.read_text())
    nodes = {n["id"]: n for n in bm["nodes"]}
    at6 = [e for e in bm["edges"] if e["type"] == "calls" and e.get("line") == 6]
    assert [e for e in at6 if e["is_resolved"]] == []
    (stub,) = at6
    assert sorted(nodes[c]["span"]["start_line"] for c in stub["meta"]["candidates"]) == [2, 3]
    at7 = [e for e in bm["edges"] if e["type"] == "calls" and e.get("line") == 7]
    assert [nodes[e["dst"]]["name"] for e in at7 if e["is_resolved"]] == ["run"]
    assert all("candidates" not in (e.get("meta") or {}) for e in at7)
