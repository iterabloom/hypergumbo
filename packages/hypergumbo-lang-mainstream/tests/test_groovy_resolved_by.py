# SPDX-License-Identifier: AGPL-3.0-or-later
"""Each Groovy call route stamps what scoped its choice (WI-hirol, ADR-0064).

``Edge.meta["resolved_by"]`` (:mod:`hypergumbo_core.resolved_by`) names the
evidence that chose a call-family edge's target. One fixture line per route:

* a bare ``helper()`` found under the enclosing class is ``own_type`` (the
  analyzer);
* ``s.run()`` on a typed local is ``receiver_type`` (the linker, through the
  type the variable's declaration writes);
* ``Main.helper()`` names its owner: ``qualified`` (the linker; in a
  method that does not reach ``helper`` otherwise: one edge per caller and
  target);
* a script's call of its own ``def`` is ``own_type`` (the analyzer: a
  script's functions are methods of its class);
* a function another script declares is not bound: no ``same_file`` and no
  ``name`` bind is left in the analyzer.
"""
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/groovy.py
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.ir import Edge
from hypergumbo_lang_mainstream.groovy import analyze_groovy

_FILES = {
    "src/Svc.groovy": "class Svc {\n    def run() {}\n}\n",
    "src/far.groovy": "def farTop() {}\n",
    "src/script.groovy": "def top() {}\ntop()\n",
    "src/Main.groovy": """class Main {
    def helper() {}
    def go() {
        helper()
        Svc s = new Svc()
        s.run()
        farTop()
    }
    def other() {
        Main.helper()
    }
}
""",
}


def _edges(root: Path) -> list[Edge]:
    from hypergumbo_core.linkers.inherited_calls import link_inherited_calls
    from hypergumbo_core.linkers.registry import LinkerContext

    for rel, text in _FILES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    result = analyze_groovy(root)
    linked = link_inherited_calls(LinkerContext(
        repo_root=root, symbols=result.symbols, edges=result.edges,
        import_scopes=result.import_scopes,
    ))
    return list(result.edges) + list(linked.edges)


def _mark(edges: list[Edge], line: int, dst_name: str, path_end: str = "Main.groovy") -> str:
    hits = [
        e for e in edges
        if e.edge_type == "calls" and e.is_resolved and e.line == line
        and e.dst.split(":")[-2] == dst_name and path_end in e.src
    ]
    assert len(hits) == 1, [(e.line, e.dst) for e in edges]
    return hits[0].meta["resolved_by"]


def test_every_route_of_one_file(tmp_path: Path) -> None:
    edges = _edges(tmp_path)
    assert _mark(edges, 4, "Main.helper") == "own_type"
    assert _mark(edges, 6, "Svc.run") == "receiver_type"
    assert _mark(edges, 10, "Main.helper") == "qualified"
    assert _mark(edges, 2, "top", "script.groovy") == "own_type"
    assert not [e for e in edges if e.is_resolved and e.line == 7 and "Main.groovy" in e.src]
