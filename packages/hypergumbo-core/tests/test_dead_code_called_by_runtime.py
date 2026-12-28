# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/cli.py, packages/hypergumbo-core/src/hypergumbo_core/commands/dead_code.py, packages/hypergumbo-core/src/hypergumbo_core/commands/dead_code_evidence.py
"""``dead-code-maybe`` withholds a callable a runtime calls, with the reason.

A member an XPCOM macro makes (``AddRef``, ``Release``, ``QueryInterface``,
a cycle-collection participant's ``Traverse``) is called by smart pointers,
XPCOM or the collector, never by a call the tree spells. The analyzer records
who calls it as the symbol fact ``called_by_runtime``; unreached, such a
callable is listed in ``called_by_runtime_withheld`` with the fact as
``called_by``, never in ``dead_candidates``. Each arm goes through
``cmd_dead_code_maybe`` with hand-built nodes and edges.
"""
from __future__ import annotations

import argparse
import io
import json
import sys
from pathlib import Path
from typing import Any, Optional

from hypergumbo_core.cli import cmd_dead_code_maybe


def _node(name: str, kind: str, line: int, called_by: Optional[str] = None,
          exported: bool = False) -> dict[str, Any]:
    node: dict[str, Any] = {
        "id": f"cpp:src/a.cc:{line}-{line + 1}:{name}:{kind}", "name": name,
        "kind": kind, "language": "cpp", "path": "src/a.cc",
        "span": {"start_line": line, "end_line": line + 1},
    }
    if called_by is not None:
        node["meta"] = {"called_by_runtime": called_by}
    if exported:
        node["supply_chain"] = {"is_exported": True}
    return node


MAIN = _node("main", "function", 1, exported=True)
USED = _node("Pond::Used", "method", 11)            # called: the group has call evidence
ADDREF = _node("Pond::AddRef", "method", 13, called_by="refcounting")
QI = _node("Pond::QueryInterface", "method", 15, called_by="query_interface")
TRAVERSE = _node("Pond::cycleCollection::TraverseNative", "method", 17,
                 called_by="cycle_collector")
NOTE = _node("NoteChild", "function", 30)            # what only Traverse calls
PLAIN = _node("Pond::Plain", "method", 19)           # no fact: a candidate


def _report(tmp_path: Path, fmt: str = "json") -> Any:
    nodes = [MAIN, USED, ADDREF, QI, TRAVERSE, NOTE, PLAIN]
    edges = [
        {"src": MAIN["id"], "dst": USED["id"], "type": "calls", "line": 1},
        {"src": TRAVERSE["id"], "dst": NOTE["id"], "type": "calls", "line": 17},
    ]
    bm = tmp_path / "hg.json"
    bm.write_text(json.dumps({"schema_version": "0.26.4", "nodes": nodes, "edges": edges}))
    args = argparse.Namespace(
        path=str(tmp_path), input=str(bm), format=fmt,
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
    return json.loads(out.getvalue()) if fmt == "json" else out.getvalue()


def test_a_runtime_called_member_is_withheld_with_its_reason(tmp_path: Path) -> None:
    report = _report(tmp_path)
    assert report["no_call_evidence_withheld"] == []  # or the rest is vacuous
    assert {d["name"]: d["called_by"] for d in report["called_by_runtime_withheld"]} == {
        "Pond::AddRef": "refcounting",
        "Pond::QueryInterface": "query_interface",
        "Pond::cycleCollection::TraverseNative": "cycle_collector",
    }
    assert report["summary"]["withheld_called_by_runtime"] == 3
    dead = {d["name"] for d in report["dead_candidates"]}
    assert "Pond::Plain" in dead  # CONTROL: no fact, still a candidate
    assert not dead & {"Pond::AddRef", "Pond::QueryInterface",
                       "Pond::cycleCollection::TraverseNative", "NoteChild"}


def test_what_only_a_runtime_called_member_reaches_goes_with_it(tmp_path: Path) -> None:
    through = {
        d["name"]: d["through"] for d in _report(tmp_path)["withheld_reached_from_withheld"]
    }
    assert through == {"NoteChild": ["called_by_runtime"]}


def test_the_text_view_says_who_calls_them(tmp_path: Path) -> None:
    text = _report(tmp_path, fmt="text")
    assert "withheld, called by a runtime:   3" in text
    assert "    cycle_collector: 1" in text
