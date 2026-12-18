# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/finalize.py
"""A map does not depend on the folder the analysed tree sits in.

Analyzers and linkers mint ids and keys (``ir.mint_edge_id``, the edge key, a
usage context's id) from paths that are absolute; ``finalize._relativize_ir_paths``
makes the paths repo-relative and mints the edge ids and keys again from them,
every reference to an old id (``derived_from``, an id in ``meta``) following,
and the analyzers' path normalisation mints a usage context's id again. The
survey runs the relativisation after the linkers too, before a fingerprint or
an edge key is derived from a linker's absolute path.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.finalize import _relativize_ir_paths
from hypergumbo_core.ir import Edge, _compute_edge_key, mint_edge_id


def _edges_under(root: str) -> list[Edge]:
    src = f"python:{root}/a.py:1-3:f:function"
    dst = f"python:{root}/b.py:1-2:g:function"
    call = Edge.create(src=src, dst=dst, edge_type="calls", line=2, origin="t", origin_run_id="r")
    # A second call site whose dst was retargeted after minting onto the
    # first one's endpoints: two edges, one set of relative facts.
    moved = Edge.create(src=src, dst=f"python:{root}/c.py:1-2:h:function",
                        edge_type="calls", line=2, origin="t", origin_run_id="r")
    moved.dst = dst
    citing = Edge.create(src=src, dst="python:external:0-0:x:unresolved",
                         edge_type="calls", line=3, origin="t", origin_run_id="r")
    citing.derived_from = [call.id]
    citing.meta = {"stub": call.id, "stubs": [moved.id], "by": {"k": call.id}}
    return [call, moved, citing]


def _relativized(root: str) -> list[Edge]:
    edges = _edges_under(root)
    _relativize_ir_paths(Path(root), [], edges, [])
    return edges


def test_ids_are_minted_again_from_the_relative_endpoints() -> None:
    call, moved, citing = _relativized("/one/repo")
    assert call.id == mint_edge_id(
        "python:a.py:1-3:f:function", "python:b.py:1-2:g:function", "calls", 2,
    )
    assert moved.id != call.id
    assert call.edge_key == moved.edge_key == _compute_edge_key(
        "python:a.py:1-3:f:function", "python:b.py:1-2:g:function", "calls",
    )
    assert citing.derived_from == [call.id]
    assert citing.meta == {"stub": call.id, "stubs": [moved.id], "by": {"k": call.id}}


def test_two_roots_give_the_same_ids() -> None:
    here = _relativized("/one/repo")
    there = _relativized("/elsewhere/deeper/repo")
    assert [e.id for e in here] == [e.id for e in there]
    assert [e.derived_from for e in here] == [e.derived_from for e in there]
    assert [e.meta for e in here] == [e.meta for e in there]


def test_an_edge_without_the_prefix_keeps_its_id() -> None:
    edge = Edge.create(src="python:a.py:1-3:f:function", dst="python:b.py:1-2:g:function",
                       edge_type="calls", line=2, origin="t", origin_run_id="r")
    edge.id = "edge:sha256:kept"
    _relativize_ir_paths(Path("/r"), [], [edge], [])
    assert edge.id == "edge:sha256:kept"


def _survey(root: Path, out: Path) -> dict:
    run_behavior_map(repo_root=root, out_path=out, include_sketch_precomputed=False,
                     reproducible=True)
    return json.loads(out.read_text())


_APP = """from flask import Flask

app = Flask(__name__)


def helper(x):
    return x + 1


@app.route("/items", methods=["GET"])
def list_items():
    return helper(2)
"""

_SPEC = """openapi: 3.0.0
info: {title: t, version: '1'}
paths:
  /items:
    get:
      operationId: listItems
"""


_URLS = """from django.urls import path

from app import list_items

urlpatterns = [path("items/", list_items)]
"""


def test_a_survey_of_one_tree_in_two_folders_gives_the_same_map(tmp_path: Path) -> None:
    """Nodes, edges and usage contexts, every id and key included."""
    first = tmp_path / "a" / "proj"
    first.mkdir(parents=True)
    (first / "app.py").write_text(_APP)
    (first / "openapi.yaml").write_text(_SPEC)
    (first / "urls.py").write_text(_URLS)
    second = tmp_path / "b" / "deeper" / "proj"
    shutil.copytree(first, second)
    maps = [_survey(first, tmp_path / "a.json"), _survey(second, tmp_path / "b.json")]
    for key in ("nodes", "edges", "usage_contexts"):
        assert maps[0][key] and maps[0][key] == maps[1][key], key
    origins = {o for e in maps[0]["edges"] for o in e["origin"]}
    assert "openapi-linker" in origins
