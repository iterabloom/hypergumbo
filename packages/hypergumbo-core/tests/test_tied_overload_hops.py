# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/cli.py, packages/hypergumbo-core/src/hypergumbo_core/commands/dead_code.py, packages/hypergumbo-core/src/hypergumbo_core/commands/dead_code_evidence.py, packages/hypergumbo-core/src/hypergumbo_core/commands/survey.py
"""A call left tied among one callable's overloads reaches each of them in
the dead-code walk (ADR-0064 ruling 4; ``cli.tied_overload_hops``).

The shared resolution leaves a call unresolved where the argument count and
types leave several overloads of one name on one type, and the stub keeps
them in ``meta["candidates"]``. When every candidate is a declaration of one
qualified name, the call runs one of them, so ``dead-code-maybe`` reaches
each from the caller; without that, every overload the tie rule leaves
unbound reads dead. Candidates of different qualified names (two packages
that each supply the name) are no reach. The end-to-end case stamps a
Python map's edges by hand: the rule is the key's, not the language's.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import (
    cmd_dead_code_maybe,
    run_behavior_map,
    tied_overload_hops,
    unresolved_call_hops,
)
from hypergumbo_core.commands.dead_code_evidence import (
    tied_overload_edges,
    unresolved_call_edges,
)


def _node(node_id: str, qualified: str | None) -> dict[str, Any]:
    return {"id": node_id, "name": node_id, "kind": "method", "qualified_name": qualified}


NODES = [_node("p", "A.set"), _node("q", "A.set"), _node("r", "B.set"),
         _node("s", None), _node("t", None)]


def test_one_qualified_name_is_a_reach() -> None:
    edges: list[dict[str, Any]] = [
        {"src": "a", "dst": "x:set:unresolved", "type": "calls", "is_resolved": False,
         "meta": {"candidates": ["p", "q"]}},
        # Collapsed sites that disagreed: each site's list on its own.
        {"src": "b", "dst": "x:set:unresolved", "type": "calls", "is_resolved": False,
         "meta": {"candidates_values": [None, ["p", "q"], ["p", "r"]]}},
    ]
    assert tied_overload_hops(NODES, edges) == [("a", "p"), ("a", "q"), ("b", "p"), ("b", "q")]


def test_controls_are_no_reach() -> None:
    edges: list[dict[str, Any]] = [
        # Two owners: which is meant was not known.
        {"src": "c", "dst": "x", "type": "calls", "is_resolved": False,
         "meta": {"candidates": ["p", "r"]}},
        # Declarations that record no qualified name.
        {"src": "d", "dst": "x", "type": "calls", "is_resolved": False,
         "meta": {"candidates": ["s", "t"]}},
        # A resolved edge, an edge with no meta, a list of one, a malformed value.
        {"src": "e", "dst": "p", "type": "calls", "is_resolved": True,
         "meta": {"candidates": ["p", "q"]}},
        {"src": "f", "dst": "x", "type": "calls", "is_resolved": False},
        {"src": "g", "dst": "x", "type": "calls", "is_resolved": False,
         "meta": {"candidates": ["p"]}},
        {"src": "h", "dst": "x", "type": "calls", "is_resolved": False,
         "meta": {"candidates": "p"}},
    ]
    assert tied_overload_hops(NODES, edges) == []


def test_the_same_pairs_carry_their_edge() -> None:
    """``tied_overload_edges`` and ``unresolved_call_edges`` yield, pair for
    pair, what the two hop functions list, with the edge in place of its
    caller, so a reader can say on which line the call is written."""
    nodes = [dict(n, language="java", kind="method") for n in NODES]
    nodes += [
        {"id": "a", "name": "a", "kind": "function", "language": "java"},
        {"id": "w", "name": "B.set", "kind": "method", "language": "java",
         "qualified_name": "B.set"},
    ]
    tied = {"src": "a", "dst": "x:set:unresolved", "type": "calls", "is_resolved": False,
            "line": 7, "meta": {"candidates": ["p", "q"], "callee_name": "set"}}
    named = {"src": "a", "dst": "x:set:unresolved", "type": "calls", "is_resolved": False,
             "line": 9, "meta": {"callee_name": "set"}}
    bound = {"src": "a", "dst": "w", "type": "calls", "is_resolved": True, "line": 11}
    edges: list[dict[str, Any]] = [tied, named, bound]

    assert [(edge["line"], i) for edge, i in tied_overload_edges(nodes, edges)] == [
        (7, "p"), (7, "q")]
    assert [(edge["line"], i) for edge, i in unresolved_call_edges(nodes, edges)] == [(9, "w")]
    assert tied_overload_hops(nodes, edges) == [("a", "p"), ("a", "q")]
    assert unresolved_call_hops(nodes, edges) == [("a", "w")]


APP = '''def first_overload():
    return 1


def second_overload():
    return 2


def main():
    return 0


if __name__ == "__main__":
    main()
'''


def _dead(out: Path, capsys: pytest.CaptureFixture[str]) -> set[str]:
    capsys.readouterr()
    args = argparse.Namespace(
        path=str(out.parent / "repo"), input=str(out), format="json",
        seeds="entrypoints", min_confidence=0.0,
    )
    assert cmd_dead_code_maybe(args) == 0
    return {c["name"] for c in json.loads(capsys.readouterr().out)["dead_candidates"]}


@pytest.mark.parametrize("one_name", [True, False])
def test_a_reached_tie_reaches_each_overload(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], one_name: bool,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text(APP)
    out = tmp_path / "hg.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    # Reach first: no call reaches either function.
    assert {"first_overload", "second_overload"} <= _dead(out, capsys)
    bm = json.loads(out.read_text())
    nodes = {n["name"]: n for n in bm["nodes"]}
    if one_name:
        nodes["second_overload"]["qualified_name"] = nodes["first_overload"]["qualified_name"]
    # A stub named so that no other walk admits a function by its name.
    bm["edges"].append({
        "id": "tied-stub", "src": nodes["main"]["id"], "dst": "python:external:0-0:zz:unresolved",
        "type": "calls", "line": 10, "confidence": 0.5, "is_resolved": False,
        "meta": {"callee_name": "zz", "candidates": sorted(
            [nodes["first_overload"]["id"], nodes["second_overload"]["id"]])},
    })
    out.write_text(json.dumps(bm))
    dead = _dead(out, capsys)
    if one_name:
        assert not {"first_overload", "second_overload"} & dead
    else:
        # Control: two qualified names, two owners: no reach.
        assert {"first_overload", "second_overload"} <= dead
