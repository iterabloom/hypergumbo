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
