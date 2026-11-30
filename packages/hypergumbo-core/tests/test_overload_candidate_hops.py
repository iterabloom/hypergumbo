# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/cli.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/finalize.py
"""An ambiguous overload record reaches every candidate in the dead-code walk (WI-rosog).

A call several same-named definitions can take by its argument count is one
edge, to a pick no declared fact chose (``resolution_quality='ambiguous'``),
with the definitions it admitted in ``meta["overload_candidates"]``. The call
runs one of them, so ``dead-code-maybe`` reaches each from the caller
(``overload_candidate_hops``). The rule is the key, not the language: the
end-to-end case below stamps a Python map's edge by hand, because the C++
analyzer is the only producer and core's tests run without it.

The candidate ids are written by the analyzer before the map's ids are made
repo-relative, so ``finalize._relativize_ir_paths`` rewrites a flat list of
ids as it does a string or a one-level dict.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import (
    cmd_dead_code_maybe, overload_candidate_hops, run_behavior_map,
)
from hypergumbo_core.finalize import _relativize_ir_paths
from hypergumbo_core.ir import Edge


def test_the_hops_read_the_key_and_its_per_site_values() -> None:
    edges: list[dict[str, Any]] = [
        {"src": "a", "dst": "p", "type": "calls",
         "meta": {"resolution_quality": "ambiguous", "overload_candidates": ["p", "q"]}},
        # Collapsed call sites that disagreed: the singular key is gone and a
        # site without the key is listed as None.
        {"src": "b", "dst": "p", "type": "calls",
         "meta": {"overload_candidates_values": [None, ["p", "r"]]}},
        # Control: an edge that is no record, and one with no meta.
        {"src": "c", "dst": "p", "type": "calls", "meta": {"resolution_quality": "recovery"}},
        {"src": "d", "dst": "p", "type": "calls"},
    ]
    assert overload_candidate_hops(edges) == [
        ("a", "p"), ("a", "q"), ("b", "p"), ("b", "r"),
    ]


APP = '''import sys


def picked():
    return 1


def other_candidate():
    return 2


def never_called():
    return 3


def main():
    return picked()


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


def test_a_reached_record_reaches_each_candidate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text(APP)
    out = tmp_path / "hg.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    # Reach first: without a record the other candidate is a candidate.
    assert {"other_candidate", "never_called"} <= _dead(out, capsys)
    bm = json.loads(out.read_text())
    ids = {n["name"]: n["id"] for n in bm["nodes"]}
    call = [
        e for e in bm["edges"]
        if e["type"] == "calls" and e["src"] == ids["main"] and e["dst"] == ids["picked"]
    ]
    assert len(call) == 1
    call[0]["meta"] = {
        **(call[0].get("meta") or {}),
        "resolution_quality": "ambiguous",
        "overload_candidates": [ids["picked"], ids["other_candidate"]],
    }
    out.write_text(json.dumps(bm))
    dead = _dead(out, capsys)
    assert "other_candidate" not in dead
    assert "picked" not in dead
    # Control: a function no record lists stays a candidate.
    assert "never_called" in dead


def test_a_list_of_ids_in_edge_meta_is_made_repo_relative() -> None:
    repo = Path("/repo/root")
    edge = Edge(
        id="e1", src="cpp:/repo/root/a.cpp:1-2:K..run:method",
        dst="cpp:/repo/root/a.cpp:3-3:K..f:method", edge_type="calls", line=1,
        origin="test", origin_run_id="test",
    )
    edge.meta = {
        "overload_candidates": [
            "cpp:/repo/root/a.cpp:3-3:K..f:method", "cpp:/repo/root/a.cpp:4-4:K..f:method",
        ],
        "call_lines": [1, 2],  # not ids: untouched
    }
    _relativize_ir_paths(repo, [], [edge], [])
    assert edge.meta["overload_candidates"] == [
        "cpp:a.cpp:3-3:K..f:method", "cpp:a.cpp:4-4:K..f:method",
    ]
    assert edge.meta["call_lines"] == [1, 2]
