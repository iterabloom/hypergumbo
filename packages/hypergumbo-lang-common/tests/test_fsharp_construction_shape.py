# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/fsharp.py
"""What an F# construction draws (the construction ruling of 2026-12-08).

Every construction site has ONE ``instantiates`` edge, to the type. The
primary constructor has no symbol of its own, so a construction it takes is
that edge alone. When the argument count selects exactly one additional
``new(...)`` constructor, a ``calls`` edge from the same caller at the same
line goes to it, marked ``call_construct="constructor"``. Several
constructors taking the count are a tie: the type edge alone. No
``instantiates`` edge lands on a constructor.
"""
from __future__ import annotations

import json
from pathlib import Path

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.construction import construction_calls
from hypergumbo_lang_common.fsharp import analyze_fsharp

_SHAPES = """module Shapes

type Box(x: int) =
    new() = Box(0)
    member this.X = x

type Pair(a: int, b: int) =
    new(a: int) = Pair(a, 0)
    new(s: string) = Pair(1, 1)
    member this.Sum = a + b

let chosen () = Box()
let primary () = Box(1)
let tied () = Pair(3)
"""


def _at(tmp_path: Path, src: str) -> list[tuple]:
    """``(type, dst name, dst kind, call_construct, ambiguous?)`` of the
    call-family edges from the function ``src``, sorted, with their lines."""
    (tmp_path / "Shapes.fs").write_text(_SHAPES)
    result = analyze_fsharp(tmp_path)
    by_id = {s.id: s for s in result.symbols}
    return sorted(
        (e.edge_type, by_id[e.dst].name, by_id[e.dst].kind,
         (e.meta or {}).get("call_construct"),
         (e.meta or {}).get("resolution_quality") == "ambiguous", e.line)
        for e in result.edges
        if e.edge_type in ("calls", "instantiates") and by_id.get(e.src)
        and by_id[e.src].name == src
    )


def test_a_chosen_constructor_is_a_marked_calls_beside_the_type_edge(tmp_path: Path) -> None:
    assert _at(tmp_path, "chosen") == [
        ("calls", "Box.new", "constructor", "constructor", False, 12),
        ("instantiates", "Box", "class", "constructor", False, 12),
    ]


def test_the_primary_constructor_is_the_type_edge_alone(tmp_path: Path) -> None:
    assert _at(tmp_path, "primary") == [
        ("instantiates", "Box", "class", "constructor", False, 13),
    ]


def test_a_tie_among_constructors_leaves_the_type_edge_alone(tmp_path: Path) -> None:
    assert _at(tmp_path, "tied") == [
        ("instantiates", "Pair", "class", "constructor", False, 14),
    ]


def test_the_site_reaches_the_constructor_it_chose_alone(tmp_path: Path) -> None:
    """In the whole map the shared readers pair the type edge with the marked
    ``calls``: ``V(1)`` reaches the one-argument constructor and not the
    two-argument one."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "V.fs").write_text("""module Demo

type V =
    val X: int
    new(x) = { X = x }
    new(x, y) = { X = x + y }
let one () = V(1)
""")
    out = tmp_path / "out.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    data = json.loads(out.read_text())
    nodes = {n["id"]: n for n in data["nodes"]}
    reached = [
        (nodes[src]["name"], nodes[init]["span"]["start_line"], line)
        for src, init, line in construction_calls(data["nodes"], data["edges"])
    ]
    assert reached == [("one", 5, 7)]
    made = [
        nodes[e["dst"]]["kind"] for e in data["edges"]
        if e["type"] == "instantiates" and nodes[e["src"]]["name"] == "one"
    ]
    assert made == ["class"]
