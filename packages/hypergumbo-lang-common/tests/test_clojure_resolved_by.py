# SPDX-License-Identifier: AGPL-3.0-or-later
"""``resolved_by`` on Clojure's call edges (audit 0030, WI-hirol; ADR-0064).

One fixture per route the analyzer binds itself: an unqualified name that is
a var of the caller's own namespace is ``same_module``. A name the file
neither declares nor refers is no edge of the analyzer: it is reported, and
the shared linkers bind it only through the file's table (here there is
none: ``main.clj`` requires nothing, so ``helper`` stays unresolved).
"""
from pathlib import Path

from hypergumbo_lang_common.clojure import analyze_clojure


def _edge(result, src: str, dst: str, edge_type: str = "calls"):
    found = [
        e for e in result.edges
        if e.edge_type == edge_type and f":{src}:" in e.src and f":{dst}:" in e.dst
    ]
    assert len(found) == 1, f"{edge_type} {src} -> {dst}: {len(found)} edge(s)"
    return found[0]


def test_own_namespace_route_and_an_unrequired_name(tmp_path: Path) -> None:
    (tmp_path / "util.clj").write_text(
        "(ns util)\n(defn helper [x] x)\n"
        "(defn local-a [] (local-b))\n(defn local-b [] 1)\n"
    )
    (tmp_path / "main.clj").write_text("(ns main)\n(defn run [] (helper 1))\n")
    result = analyze_clojure(tmp_path)
    assert _edge(result, "local-a", "local-b").meta["resolved_by"] == "same_module"
    stub = _edge(result, "run", "helper")
    assert not stub.is_resolved and "resolved_by" not in stub.meta
