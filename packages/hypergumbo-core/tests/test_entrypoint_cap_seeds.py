# SPDX-License-Identifier: AGPL-3.0-or-later
"""The entrypoint cap is a display cap: it sizes by code and seeds nothing (WI-mitoj).

``apply_rank_floor_and_cap`` keeps ``compute_entrypoint_cap(n)`` entries of the
ranked candidates, a readable overview. Two things leaked through it:

* ``n`` was every node of the map, external stand-ins included, so a change
  that only minted or merged stand-ins moved the cap, and with it which
  entries the overview kept. ``n`` is now the map's nodes that are not
  external-boundary stand-ins (``entrypoint_cap_basis``).
* ``dead-code-maybe`` seeded its reachability walk from the capped overview,
  so an entry past the cap made its whole call tree a dead-code candidate,
  decided by the rank order among equals. It now seeds from the candidates
  floored but not capped (``apply_rank_floor``): the floor drops entries
  ranked as not-really-entries (test code x0.1, demoted library exports),
  which must not seed a production reachability walk either.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import cmd_dead_code_maybe
from hypergumbo_core.entrypoints import (
    BASE_ENTRYPOINT_CAP,
    apply_rank_floor,
    apply_rank_floor_and_cap,
    detect_entrypoint_candidates,
    detect_entrypoints,
    entrypoint_cap_basis,
)
from hypergumbo_core.ir import Edge, Span, Symbol


def _handler(i: int, path: str | None = None) -> Symbol:
    p = path or f"src/h{i}.py"
    return Symbol(
        id=f"python:{p}:1-9:H{i}.do_GET:method", name=f"H{i}.do_GET",
        kind="method", language="python", path=p, span=Span(1, 9, 0, 0),
        meta={"concepts": [
            {"concept": "route_handler", "framework": "python-http-server"},
        ]},
    )


def _work(i: int, path: str | None = None) -> Symbol:
    p = path or f"src/h{i}.py"
    return Symbol(
        id=f"python:{p}:10-12:work{i}:function", name=f"work{i}",
        kind="function", language="python", path=p, span=Span(10, 12, 0, 0),
    )


def _stand_in(j: int) -> Symbol:
    return Symbol(
        id=f"python:ext{j}:0-0:x:external_symbol", name="x",
        kind="external_symbol", language="python", path=f"ext{j}",
        span=Span(0, 0, 0, 0), meta={"external_boundary": True},
    )


def _graph(n: int) -> tuple[list[Symbol], list[Edge]]:
    nodes: list[Symbol] = []
    edges: list[Edge] = []
    for i in range(n):
        h, w = _handler(i), _work(i)
        nodes += [h, w]
        edges.append(Edge.create(
            src=h.id, dst=w.id, edge_type="calls", line=2,
            origin="test", origin_run_id="test",
        ))
    return nodes, edges


class TestCapBasis:
    def test_stand_ins_do_not_count_toward_the_cap(self) -> None:
        nodes, edges = _graph(3000)  # 6,000 code nodes -> cap 60
        code_cap = len(detect_entrypoints(nodes, edges))
        assert code_cap == 60
        with_stand_ins = nodes + [_stand_in(j) for j in range(4000)]
        assert entrypoint_cap_basis(with_stand_ins) == 6000
        # Control: 4,000 stand-ins would have raised the cap to 100.
        assert len(with_stand_ins) // 100 == 100
        assert len(detect_entrypoints(with_stand_ins, edges)) == code_cap

    def test_dict_nodes_count_the_same_way(self) -> None:
        nodes = [_work(0).to_dict(), _stand_in(0).to_dict()]
        assert entrypoint_cap_basis(nodes) == 1


class TestRankFloor:
    def test_floor_drops_test_code_and_keeps_order(self) -> None:
        prod = [_handler(i) for i in range(3)]
        fixture = _handler(9, path="tests/test_srv.py")
        cands = detect_entrypoint_candidates(prod + [fixture], [])
        floored = apply_rank_floor(cands)
        assert fixture.id in {c.symbol_id for c in cands}
        assert fixture.id not in {c.symbol_id for c in floored}
        assert [c.symbol_id for c in floored] == [
            c.symbol_id for c in cands if c.symbol_id != fixture.id
        ]
        # The overview is the floor, then the cap.
        assert [c.symbol_id for c in apply_rank_floor_and_cap(cands, prod)] == [
            c.symbol_id for c in floored
        ]


def _dead(tmp_path: Path, n: int, capsys: pytest.CaptureFixture[str],
          seeds: str = "entrypoints") -> dict[str, Any]:
    nodes, edges = _graph(n)
    out = tmp_path / "hg.json"
    out.write_text(json.dumps({
        "nodes": [s.to_dict() for s in nodes],
        "edges": [e.to_dict() for e in edges],
    }))
    (tmp_path / "repo").mkdir()
    capsys.readouterr()
    args = argparse.Namespace(
        path=str(tmp_path / "repo"), input=str(out), format="json",
        seeds=seeds, min_confidence=0.0,
    )
    assert cmd_dead_code_maybe(args) == 0
    return json.loads(capsys.readouterr().out)


class TestDeadCodeSeedsUncapped:
    def test_entries_past_the_display_cap_still_seed(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        n = BASE_ENTRYPOINT_CAP + 10
        nodes, edges = _graph(n)
        # Reach: the overview really is capped below the handlers.
        assert len(detect_entrypoints(nodes, edges)) == BASE_ENTRYPOINT_CAP
        report = _dead(tmp_path, n, capsys)
        assert report["summary"]["seed_count"] == n
        assert report["summary"]["dead_candidates"] == 0
        assert report["dead_candidates"] == []

    def test_control_under_the_cap(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        report = _dead(tmp_path, 5, capsys)
        assert report["summary"]["seed_count"] == 5
        assert report["summary"]["dead_candidates"] == 0
