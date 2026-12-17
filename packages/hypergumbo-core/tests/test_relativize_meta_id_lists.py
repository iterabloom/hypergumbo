# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/finalize.py
"""A flat list of node ids in edge meta is made repo-relative.

An analyzer writes the ids a refused tie was among (``meta["candidates"]``,
:mod:`hypergumbo_core.candidates`) before the map's ids are made
repo-relative, so ``finalize._relativize_ir_paths`` rewrites a flat list of
ids as it does a string or a one-level dict; a reader that matches the list
against the nodes (``cli.tied_overload_hops``) otherwise finds none of them.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.finalize import _relativize_ir_paths
from hypergumbo_core.ir import Edge


def test_a_list_of_ids_in_edge_meta_is_made_repo_relative() -> None:
    repo = Path("/repo/root")
    edge = Edge(
        id="e1", src="cpp:/repo/root/a.cpp:1-2:K..run:method",
        dst="cpp:external:0-0:f:unresolved", edge_type="calls", line=1,
        origin="test", origin_run_id="test",
    )
    edge.meta = {
        "candidates": [
            "cpp:/repo/root/a.cpp:3-3:K..f:method", "cpp:/repo/root/a.cpp:4-4:K..f:method",
        ],
        "call_lines": [1, 2],  # not ids: untouched
    }
    _relativize_ir_paths(repo, [], [edge], [])
    assert edge.meta["candidates"] == [
        "cpp:a.cpp:3-3:K..f:method", "cpp:a.cpp:4-4:K..f:method",
    ]
    assert edge.meta["call_lines"] == [1, 2]


def test_ids_and_paths_are_shared_strings_after_relativizing() -> None:
    """An edge end that names a symbol is that symbol's id string, and one
    path is one string, so a large map does not hold a copy per edge end."""
    from hypergumbo_core.ir import Span, Symbol

    repo = Path("/repo/root")

    def sym(name: str, line: int) -> Symbol:
        return Symbol(
            id=f"cpp:/repo/root/a.cpp:{line}-{line}:{name}:function", name=name,
            kind="function", language="cpp", path="/repo/root/a.cpp",
            span=Span(line, line, 0, 1), origin="test", origin_run_id="test",
        )

    caller, callee = sym("f", 1), sym("g", 2)
    edge = Edge(
        id="e1", src="".join(["cpp:/repo/root/a.cpp:1-1:f:function"]),
        dst="".join(["cpp:/repo/root/a.cpp:2-2:g:function"]), edge_type="calls",
        line=1, origin="test", origin_run_id="test",
    )
    outside = Edge(
        id="e2", src="cpp:a.cpp:1-1:f:function",
        dst="cpp:external:0-0:h:unresolved", edge_type="calls", line=1,
        origin="test", origin_run_id="test",
    )
    _relativize_ir_paths(repo, [caller, callee], [edge, outside], [])
    assert (edge.src, edge.dst) == (caller.id, callee.id)
    assert edge.src is caller.id and edge.dst is callee.id
    assert outside.src is caller.id
    assert outside.dst == "cpp:external:0-0:h:unresolved"
    assert caller.path == "a.cpp" and caller.path is callee.path


def test_edge_create_interns_the_stamped_language() -> None:
    a = Edge.create(src="".join(["cpp:a.cpp:1-1:f:function"]), dst="cpp:b",
                    edge_type="calls", line=1, origin="t", origin_run_id="t")
    b = Edge.create(src="".join(["cpp:c.cpp:1-1:g:function"]), dst="cpp:b",
                    edge_type="calls", line=1, origin="t", origin_run_id="t")
    assert a.evidence_lang == "cpp" and a.evidence_lang is b.evidence_lang
