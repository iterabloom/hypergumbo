# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/cli.py, packages/hypergumbo-core/src/hypergumbo_core/commands/dead_code.py, packages/hypergumbo-core/src/hypergumbo_core/commands/dead_code_evidence.py
"""``dead-code-maybe`` steps from a constructed type onto the members the
language runs on it.

A destructor, an operator, a conversion or an external trait's method runs
with no call naming it. The analyzer records how as the symbol meta key
``runs_with_type``; the dead-code walk reads ``construction.runs_with_type_hops``
on its own graph, beside the initializer hop. The licence is the conjunction:
the type is constructed AND the member carries a value of the set. Each arm
below goes through ``cmd_dead_code_maybe`` itself, with hand-built nodes and
edges, because the helper being right is not the same as it being wired.
"""
from __future__ import annotations

import argparse
import io
import json
import sys
from pathlib import Path
from typing import Any, Optional

from hypergumbo_core.cli import cmd_dead_code_maybe


def _node(name: str, kind: str, line: int, runs: Optional[str] = None,
          exported: bool = False) -> dict[str, Any]:
    node: dict[str, Any] = {
        "id": f"cpp:src/a.cc:{line}-{line + 1}:{name}:{kind}", "name": name,
        "kind": kind, "language": "cpp", "path": "src/a.cc",
        "span": {"start_line": line, "end_line": line + 1},
    }
    if runs is not None:
        node["meta"] = {"runs_with_type": runs}
    if exported:
        node["supply_chain"] = {"is_exported": True}
    return node


MAIN = _node("main", "function", 1, exported=True)
S = _node("S", "struct", 10)
S_USED = _node("S::used", "method", 11)          # called: the (cpp, method) group has call evidence
S_DTOR = _node("S::~S", "method", 13, runs="destructor")
S_PLAIN = _node("S::plain", "method", 15)        # no fact
S_ODD = _node("S::odd", "method", 17, runs="finalizer")  # a value outside the set
CLEANUP = _node("cleanup", "function", 30)       # what the destructor calls
T = _node("T", "struct", 40)                     # nothing constructs T
T_DTOR = _node("T::~T", "method", 41, runs="destructor")


def _edge(src: dict[str, Any], dst: dict[str, Any], etype: str) -> dict[str, Any]:
    return {"src": src["id"], "dst": dst["id"], "type": etype, "line": src["span"]["start_line"]}


def _dead(tmp_path: Path, *, construct_s: bool = True) -> set[str]:
    edges = [
        _edge(MAIN, S_USED, "calls"),
        _edge(S_DTOR, CLEANUP, "calls"),
        *(_edge(S, m, "contains") for m in (S_USED, S_DTOR, S_PLAIN, S_ODD)),
        _edge(T, T_DTOR, "contains"),
    ]
    if construct_s:
        edges.append(_edge(MAIN, S, "instantiates"))
    bm = tmp_path / "hg.json"
    bm.write_text(json.dumps({
        "schema_version": "0.26.4",
        "nodes": [MAIN, S, S_USED, S_DTOR, S_PLAIN, S_ODD, CLEANUP, T, T_DTOR],
        "edges": edges,
    }))
    args = argparse.Namespace(
        path=str(tmp_path), input=str(bm), format="json",
        seeds="exports", min_confidence=0.0, cross_lang_threshold=0,
    )
    out, err = io.StringIO(), io.StringIO()
    old = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = out, err
    try:
        rc = cmd_dead_code_maybe(args)
    finally:
        sys.stdout, sys.stderr = old
    assert rc == 0, err.getvalue()
    report = json.loads(out.getvalue())
    # Reach: the (cpp, method) and (cpp, function) groups are reported, not
    # withheld for want of call evidence, or every assertion below is vacuous.
    assert report["no_call_evidence_withheld"] == []
    return {d["name"] for d in report["dead_candidates"]}


def test_the_destructor_of_a_constructed_type_is_not_a_candidate(tmp_path: Path) -> None:
    dead = _dead(tmp_path)
    assert "S::~S" not in dead
    assert "cleanup" not in dead  # the walk goes on from the destructor


def test_the_destructor_of_a_type_nothing_constructs_is_a_candidate(tmp_path: Path) -> None:
    """CONTROL, the other half of the conjunction."""
    assert "T::~T" in _dead(tmp_path)


def test_without_the_construction_the_same_destructor_is_a_candidate(tmp_path: Path) -> None:
    """CONTROL on the same member: only the construction edge differs."""
    dead = _dead(tmp_path, construct_s=False)
    assert {"S::~S", "cleanup"} <= dead


def test_a_member_without_the_fact_is_a_candidate(tmp_path: Path) -> None:
    """``contains`` alone confers nothing."""
    assert "S::plain" in _dead(tmp_path)


def test_a_member_with_a_value_outside_the_set_is_a_candidate(tmp_path: Path) -> None:
    assert "S::odd" in _dead(tmp_path)
