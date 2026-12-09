# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/v_lang.py
"""V methods are named the way Go names them, and a selector call is a call.

``fn (p Point) norm(k int)`` is the method ``Point.norm`` (the Go analyzer's
``Symbol.name`` for the same construct), so the containment linker can root it
at ``struct Point``; its stable id keeps hashing the bare ``norm`` beside the
receiver-scoped ``Point/norm``, so the rename moves no stable id.

``p.norm(2)`` emitted no edge at all, so nothing reached a V method. It now
binds to ``Point.norm`` when the receiver's type is written in the caller (the
method's own receiver, a typed parameter, or ``p := Point{...}``), and is an
unresolved method call otherwise; a call on an imported module (``os.getenv``)
is an unresolved call of that module. (history: WI-mokuh)
"""
from pathlib import Path

from hypergumbo_core import resolved_by
from hypergumbo_core.overload_arity import (
    nested_qualified_name, node_declared_arity_stable_id,
)
from hypergumbo_lang_extended1.v_lang import _analyzer, analyze_v

SOURCE = """\
module main

import os
import encoding.json as j

struct Point {
\tx int
}

struct Line {
\ta Point
}

fn (p Point) norm(k int) int {
\treturn p.x + k
}

fn (mut p Point) twice() int {
\treturn p.norm(2) + helper(1)
}

fn (l &Line) norm() int {
\treturn l.a.norm(0)
}

fn helper(x int) int {
\treturn x
}

fn scale(q &Point, n int) int {
\treturn q.norm(n)
}

fn main() {
\tp := Point{x: 1}
\tp.twice()
\thelper(3)
\tmut r := &Line{}
\tr.norm()
\tos.getenv('x')
\tj.decode(1)
}
"""


def _result(tmp_path: Path):
    (tmp_path / "m.v").write_text(SOURCE)
    return analyze_v(tmp_path)


def _calls(result) -> list[tuple[str, str]]:
    names = {s.id: s.name for s in result.symbols}
    return sorted(
        (names.get(e.src, e.src), names.get(e.dst, e.dst.split(":")[-2]))
        for e in result.edges if e.edge_type == "calls"
    )


def test_a_method_is_named_by_its_receiver_type(tmp_path: Path) -> None:
    result = _result(tmp_path)
    got = sorted((s.kind, s.name) for s in result.symbols)
    assert got == [
        ("function", "helper"), ("function", "main"), ("function", "scale"),
        ("method", "Line.norm"), ("method", "Point.norm"),
        ("method", "Point.twice"), ("struct", "Line"), ("struct", "Point"),
    ], got
    norm = next(s for s in result.symbols if s.name == "Point.norm")
    assert norm.id == "v:m.v:14-16:Point.norm:method"


def test_the_hashed_name_stays_bare(tmp_path: Path) -> None:
    """The stable id is the one minted from the bare name, as before."""
    result = _result(tmp_path)
    norm = next(s for s in result.symbols if s.name == "Point.norm")
    _, tree = _analyzer.parse_source(_analyzer._create_parser(), SOURCE.encode())
    decl = next(
        n for n in tree.root_node.children
        if n.type == "function_declaration" and n.start_point[0] + 1 == 14
    )
    expected = node_declared_arity_stable_id(
        _analyzer, decl, kind="method", name="norm", meta=norm.meta,
        file_stable_id=_analyzer._file_anchor("m.v"),
        qualified_name=nested_qualified_name(["Point"], "norm"),
    )
    assert norm.stable_id == expected


def test_selector_calls_bind_on_the_written_receiver_type(tmp_path: Path) -> None:
    calls = _calls(_result(tmp_path))
    # The method's own receiver, a typed parameter, a ``:=`` of a struct
    # literal (also through ``&`` and ``mut``).
    assert ("Point.twice", "Point.norm") in calls
    assert ("scale", "Point.norm") in calls
    assert ("main", "Point.twice") in calls
    assert ("main", "Line.norm") in calls
    # Control: plain calls bind as before.
    assert ("Point.twice", "helper") in calls
    assert ("main", "helper") in calls


def test_a_typed_bind_says_receiver_type(tmp_path: Path) -> None:
    result = _result(tmp_path)
    twice = next(s for s in result.symbols if s.name == "Point.twice")
    norm = next(s for s in result.symbols if s.name == "Point.norm")
    edge = next(
        e for e in result.edges
        if e.edge_type == "calls" and e.src == twice.id and e.dst == norm.id
    )
    assert edge.resolved_by == resolved_by.RECEIVER_TYPE
    assert edge.meta["call_construct"] == "method"


def test_an_unknown_receiver_is_an_unresolved_method_call(tmp_path: Path) -> None:
    result = _result(tmp_path)
    line_norm = next(s for s in result.symbols if s.name == "Line.norm")
    out = [e for e in result.edges if e.edge_type == "calls" and e.src == line_norm.id]
    # ``l.a.norm(0)``: the field's type is not read, so the call is not
    # bound to either ``norm``.
    assert [e.dst for e in out] == ["v:external:0-0:norm:unresolved"]
    assert out[0].meta["call_construct"] == "method"


def test_a_call_on_an_imported_module_is_that_modules(tmp_path: Path) -> None:
    result = _result(tmp_path)
    main = next(s for s in result.symbols if s.name == "main")
    dsts = {e.dst for e in result.edges if e.edge_type == "calls" and e.src == main.id}
    assert "v:os:0-0:getenv:unresolved" in dsts
    assert "v:encoding.json:0-0:decode:unresolved" in dsts


def test_a_bare_call_never_binds_a_method(tmp_path: Path) -> None:
    """``norm(1)`` written bare cannot call a method in V: it stays unresolved
    rather than binding ``Point.norm`` by its short name."""
    (tmp_path / "m.v").write_text(
        "module main\n\nstruct Point {\n\tx int\n}\n\n"
        "fn (p Point) norm() int {\n\treturn p.x\n}\n\n"
        "fn main() {\n\tnorm(1)\n}\n"
    )
    result = analyze_v(tmp_path)
    ids = {s.id for s in result.symbols}
    calls = [e for e in result.edges if e.edge_type == "calls"]
    assert len(calls) == 1
    assert calls[0].dst not in ids


def test_only_a_single_plain_target_gives_a_type(tmp_path: Path) -> None:
    """``r, s := Point{}, 2`` and ``a.b := Point{}`` name no one variable with
    a written type, so a call on ``r`` or ``a`` stays unresolved, while the
    control ``p := Point{}`` binds."""
    (tmp_path / "m.v").write_text(
        "module main\n\nstruct Point {\n\tx int\n}\n\n"
        "fn (p Point) go() int {\n\treturn p.x\n}\n\n"
        "fn f() {\n\tr, s := Point{}, 2\n\ta.b := Point{}\n\tp := Point{}\n"
        "\tr.go()\n\ta.go()\n\tp.go()\n}\n"
    )
    result = analyze_v(tmp_path)
    assert _calls(result) == [
        ("f", "Point.go"), ("f", "go"), ("f", "go"),
    ]


def test_the_callers_own_file_holds_the_method_first(tmp_path: Path) -> None:
    """Two directories (two V modules) each declare ``Point.norm``: a call
    binds the one in its own file, whichever file the run read last."""
    method = (
        "struct Point {\n\tx int\n}\n\nfn (p Point) norm() int {\n\treturn p.x\n}\n\n"
        "fn use() int {\n\tp := Point{}\n\treturn p.norm()\n}\n"
    )
    for sub in ("a", "b"):
        (tmp_path / sub).mkdir()
        (tmp_path / sub / "m.v").write_text(f"module {sub}\n\n{method}")
    result = analyze_v(tmp_path)
    by_id = {s.id: s for s in result.symbols}
    pairs = sorted(
        (by_id[e.src].path, by_id[e.dst].path)
        for e in result.edges
        if e.edge_type == "calls" and e.src in by_id and e.dst in by_id
    )
    assert pairs == [("a/m.v", "a/m.v"), ("b/m.v", "b/m.v")]


def test_two_bindings_of_different_types_give_none(tmp_path: Path) -> None:
    """``p := Point{}`` in one arm and ``p := Line{}`` in the other: the call
    after them binds neither ``norm``; the control ``q`` binds."""
    (tmp_path / "m.v").write_text(
        "module main\n\nstruct Point {\n\tx int\n}\n\nstruct Line {\n\tx int\n}\n\n"
        "fn (p Point) norm() int {\n\treturn p.x\n}\n\n"
        "fn (l Line) norm() int {\n\treturn l.x\n}\n\n"
        "fn f(c bool) {\n\tif c {\n\t\tp := Point{}\n\t\tp.norm()\n\t} else {\n"
        "\t\tp := Line{}\n\t\tp.norm()\n\t}\n\tq := Line{}\n\tq.norm()\n}\n"
    )
    calls = _calls(analyze_v(tmp_path))
    # The first ``p.norm()`` sees only ``Point`` above it.
    assert calls == [("f", "Line.norm"), ("f", "Point.norm"), ("f", "norm")]
