# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/containment.py
"""A type alias, a typedef and an alias are members of what declares them.

THE GAP (WI-rirab). The containment linker roots a symbol only if its kind is
in ``CONTAINABLE_KINDS`` or is a container kind. ``type_alias`` (Rust, Gleam,
PureScript, and Elm once its ``type alias`` gets the kind), ``typedef`` (C,
Thrift) and ``alias`` (bash, fish, just) were neither, so no symbol of those
kinds, in any language, got a ``contains`` edge: each was an orphan of the
containment tree that slice and every containment walk read, while the
struct or function beside it was rooted at its file.

THE RULE is by kind, so it holds for every producer of the three kinds: they
are members like ``variable`` and ``const`` (a name bound to something
declared elsewhere), rooted by the same three phases. The fixtures run the
real Rust, C and bash analyzers; the hand-built case shows a dotted alias
rooted at its owner by Phase 1.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.ir import Span, Symbol
from hypergumbo_core.linkers.containment import link_containment
from hypergumbo_core.linkers.registry import LinkerContext

RUST = """pub type Foo = u32;
pub struct Bar;

mod inner {
    pub type Deep = i64;
}
"""

C = """typedef unsigned int uint;
typedef struct point { int x; int y; } point_t;
struct plain { int z; };
int f(void) { return 0; }
"""

BASH = """alias ll='ls -l'
greet() { echo hi; }
"""


def _parents(tmp_path: Path) -> dict[tuple[str, str], list[str]]:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "lib.rs").write_text(RUST)
    (repo / "t.c").write_text(C)
    (repo / "s.sh").write_text(BASH)
    out = tmp_path / "hg.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    bm: dict[str, Any] = json.loads(out.read_text())
    by_id = {n["id"]: n for n in bm["nodes"]}
    parents: dict[tuple[str, str], list[str]] = {
        (n["kind"], n["name"]): [] for n in bm["nodes"] if n["kind"] != "file"
    }
    for e in bm["edges"]:
        if e["type"] == "contains":
            child = by_id[e["dst"]]
            parents[(child["kind"], child["name"])].append(by_id[e["src"]]["name"])
    return parents


def test_aliases_typedefs_and_type_aliases_root_at_their_file(tmp_path: Path) -> None:
    parents = _parents(tmp_path)

    # Reach: the analyzers emit the symbols the assertions are about.
    for key in (
        ("type_alias", "Foo"), ("type_alias", "Deep"), ("typedef", "uint"),
        ("typedef", "point_t"), ("alias", "ll"),
    ):
        assert key in parents, sorted(parents)

    assert parents[("type_alias", "Foo")] == ["src/lib.rs"]
    assert parents[("type_alias", "Deep")] == ["src/lib.rs"]
    assert parents[("typedef", "uint")] == ["t.c"]
    assert parents[("typedef", "point_t")] == ["t.c"]
    assert parents[("alias", "ll")] == ["s.sh"]
    # Control: the struct, functions and the typedef'd struct beside them keep
    # the one file edge they had.
    assert parents[("struct", "Bar")] == ["src/lib.rs"]
    assert parents[("struct", "point")] == ["t.c"]
    assert parents[("function", "f")] == ["t.c"]
    assert parents[("function", "greet")] == ["s.sh"]


def _sym(id_: str, name: str, kind: str, start: int, end: int) -> Symbol:
    return Symbol(
        id=id_, name=name, kind=kind, language="rust", path="src/lib.rs",
        span=Span(start_line=start, end_line=end, start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
    )


def test_a_dotted_alias_roots_at_its_owner_not_its_file() -> None:
    f = _sym("rust:src/lib.rs:1-20:src/lib.rs:file", "src/lib.rs", "file", 1, 20)
    owner = _sym("rust:src/lib.rs:2-9:Shape:trait", "Shape", "trait", 2, 9)
    member = _sym("rust:src/lib.rs:3-3:Shape::Unit:type_alias", "Shape::Unit", "type_alias", 3, 3)

    result = link_containment(LinkerContext(
        repo_root=Path("/test"), symbols=[f, owner, member], edges=[],
    ))

    into_member = [(e.src, e.evidence_type) for e in result.edges if e.dst == member.id]
    assert into_member == [(owner.id, "naming_convention")]



def _at(id_: str, name: str, kind: str, cols: tuple[int, int], lines: tuple[int, int] = (2, 4)) -> Symbol:
    return Symbol(
        id=id_, name=name, kind=kind, language="c", path="t.c",
        span=Span(start_line=lines[0], end_line=lines[1], start_col=cols[0], end_col=cols[1]),
        origin="test", origin_run_id="test-run",
    )


def test_one_line_span_is_told_apart_by_columns() -> None:
    """Same lines: the columns decide which holds which. The struct nested
    in a typedef does not hold the typedef; a container whose columns do
    enclose a same-lines member still holds it."""
    f = _at("c:t.c:1-9:t.c:file", "t.c", "file", (0, 0), (1, 9))
    struct = _at("c:t.c:2-4:point:struct", "point", "struct", (8, 1))
    typedef = _at("c:t.c:2-4:point_t:typedef", "point_t", "typedef", (0, 10))
    inner = _at("c:t.c:2-4:inner:variable", "inner", "variable", (9, 0))

    result = link_containment(LinkerContext(
        repo_root=Path("/test"), symbols=[f, struct, typedef, inner], edges=[],
    ))

    parent_of = {e.dst: e.src for e in result.edges}
    assert parent_of[typedef.id] == f.id
    assert parent_of[struct.id] == f.id
    # (2, 9)-(4, 0) lies inside the struct's (2, 8)-(4, 1): the struct holds it.
    assert parent_of[inner.id] == struct.id
