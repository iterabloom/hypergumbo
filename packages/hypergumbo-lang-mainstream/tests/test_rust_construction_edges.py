# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/rust.py
"""A Rust construction is an ``instantiates`` edge onto the type it builds.

A struct expression (``Point { x, y }``, ``Self { .. }``, ``Shape::Circle { r
}``) had no edge at all, and a call whose callee is a type (the tuple struct
``Wrapper(x)``, the variant ``Shape::Square(2)``) was a ``calls`` edge onto the
struct or onto the variant's ``field`` symbol. Each is now ``instantiates``
onto the struct, or onto the enum for a variant, from the callable it is
written in (the file for a ``static`` initialiser). The name is read as a call
in the same position is, and followed through the file's import table and the
files that pass the name on. A type the tree does not declare gets no edge.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.rust import analyze_rust

_CARGO = '[package]\nname = "fx"\nversion = "0.1.0"\nedition = "2021"\n'


def _edges(root: Path, files: dict[str, str]) -> list[tuple[str, str, str, str, str]]:
    """``(type, src name, dst kind:name, evidence, resolved_by)`` of every
    ``calls`` / ``instantiates`` edge bound to a symbol of the run."""
    (root / "Cargo.toml").write_text(_CARGO)
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    result = analyze_rust(root)
    by_id = {s.id: s for s in result.symbols}
    out = []
    for e in result.edges:
        if e.edge_type not in ("calls", "instantiates") or e.dst not in by_id:
            continue
        src = by_id[e.src].name if e.src in by_id else "<file>"
        dst = by_id[e.dst]
        out.append((e.edge_type, src, f"{dst.kind}:{dst.name}", e.evidence_type, e.resolved_by))
    return sorted(out)


_TYPES = (
    "pub struct Point { pub x: i32, pub y: i32 }\n"
    "pub struct Wrapper(pub i32);\n"
    "pub enum Shape { Circle { r: i32 }, Square(i32), Empty }\n"
    "pub struct Gen<T> { pub v: T }\n"
)


def test_a_struct_expression_instantiates_its_struct(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {"src/lib.rs": _TYPES + "pub fn f() { let p = Point { x: 1, y: 2 }; }\n"})
    assert edges == [("instantiates", "f", "struct:Point", "ast_new", "same_module")]


def test_self_is_the_impls_type(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {"src/lib.rs": _TYPES + (
        "impl Point { pub fn origin() -> Self { Self { x: 0, y: 0 } } }\n"
        "impl Shape { pub fn unit() -> Self { Self::Circle { r: 1 } } }\n"
    )})
    assert edges == [
        ("instantiates", "Point::origin", "struct:Point", "ast_new", "own_type"),
        ("instantiates", "Shape::unit", "enum:Shape", "ast_new", "own_type"),
    ]


def test_a_variant_struct_expression_instantiates_the_enum(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {"src/lib.rs": _TYPES + "pub fn f() { let s = Shape::Circle { r: 1 }; }\n"})
    assert edges == [("instantiates", "f", "enum:Shape", "ast_new", "qualified")]


def test_a_turbofish_names_its_type(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {"src/lib.rs": _TYPES + "pub fn f() { let g = Gen::<u8> { v: 1 }; }\n"})
    assert edges == [("instantiates", "f", "struct:Gen", "ast_new", "same_module")]


def test_a_rooted_path_reaches_another_file(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {
        "src/lib.rs": "mod shapes;\npub fn f() { let t = crate::shapes::Thing { v: 1 }; }\n",
        "src/shapes.rs": "pub struct Thing { pub v: i32 }\n",
    })
    assert edges == [("instantiates", "f", "struct:Thing", "ast_new", "qualified")]


def test_an_import_is_followed_through_the_file_that_passes_it_on(tmp_path: Path) -> None:
    """``use crate::Thing`` binds ``lib.rs``, which declares no ``Thing`` and
    passes on ``shapes::Thing``; ``use crate::shapes`` binds the module."""
    edges = _edges(tmp_path, {
        "src/lib.rs": "mod shapes;\nmod user;\npub use shapes::Thing;\n",
        "src/shapes.rs": "pub struct Thing { pub v: i32 }\npub enum Kind { A { n: u8 } }\n",
        "src/user.rs": (
            "use crate::Thing;\nuse crate::shapes;\n"
            "pub fn f() { let t = Thing { v: 1 }; }\n"
            "pub fn g() { let k = shapes::Kind::A { n: 1 }; }\n"
        ),
    })
    assert edges == [
        ("instantiates", "f", "struct:Thing", "ast_new", "import"),
        ("instantiates", "g", "enum:Kind", "ast_new", "import"),
    ]


def test_a_static_initialiser_is_anchored_on_the_file(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {"src/lib.rs": _TYPES + "static ORIGIN: Point = Point { x: 0, y: 0 };\n"})
    assert edges == [("instantiates", "<file>", "struct:Point", "ast_new", "same_module")]


def test_a_type_the_tree_does_not_declare_gets_no_edge(tmp_path: Path) -> None:
    """The control: a library's type, an unknown name, and a struct PATTERN
    (a match arm destructures; it builds nothing)."""
    edges = _edges(tmp_path, {"src/lib.rs": _TYPES + (
        "pub fn f(p: Point) -> i32 {\n"
        "    let r = hyper::Request { v: 1 };\n"
        "    let m = Missing { v: 1 };\n"
        "    match p { Point { x, y } => x + y }\n"
        "}\n"
    )})
    assert edges == []


def test_a_call_whose_callee_is_a_type_instantiates_it(tmp_path: Path) -> None:
    """``Wrapper(3)`` and ``Shape::Square(2)`` were ``calls`` onto the struct
    and onto the variant's field symbol; a function and an associated function
    called beside them stay ``calls``."""
    edges = _edges(tmp_path, {"src/lib.rs": _TYPES + (
        "impl Point { pub fn new() -> Point { Point { x: 0, y: 0 } } }\n"
        "fn helper() {}\n"
        "pub fn f() {\n"
        "    let w = Wrapper(3);\n"
        "    let s = Shape::Square(2);\n"
        "    let p = Point::new();\n"
        "    helper();\n"
        "}\n"
    )})
    assert edges == [
        ("calls", "f", "function:helper", "ast_call", "same_module"),
        ("calls", "f", "method:Point::new", "ast_call", "qualified"),
        ("instantiates", "Point::new", "struct:Point", "ast_new", "same_module"),
        ("instantiates", "f", "enum:Shape", "ast_call", "qualified"),
        ("instantiates", "f", "struct:Wrapper", "ast_call", "same_module"),
    ]


def test_a_construction_carries_the_constructor_construct(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(_CARGO)
    (tmp_path / "src").mkdir()
    (tmp_path / "src/lib.rs").write_text(
        _TYPES + "pub fn f() { let w = Wrapper(3); let s = Shape::Square(2); let p = Point { x: 0, y: 0 }; }\n",
    )
    result = analyze_rust(tmp_path)
    metas = sorted(
        sorted((e.meta or {}).items()) for e in result.edges if e.edge_type == "instantiates"
    )
    assert metas == [[("call_construct", "constructor")]] * 3


def test_a_call_in_a_macro_body_naming_a_variant_instantiates_the_enum(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {"src/lib.rs": _TYPES + "pub fn f() { let v = vec![Shape::Square(1)]; }\n"})
    assert [e[:3] for e in edges] == [("instantiates", "f", "enum:Shape")]


def test_a_module_path_is_followed_through_a_module_the_file_declares(tmp_path: Path) -> None:
    """``inner::shapes::Thing { .. }`` with ``use crate::inner``: ``inner.rs``
    declares no ``shapes::Thing`` but binds ``shapes`` to its module file."""
    edges = _edges(tmp_path, {
        "src/lib.rs": "pub mod inner;\nmod user;\n",
        "src/inner.rs": "pub mod shapes;\n",
        "src/inner/shapes.rs": "pub struct Thing { pub v: i32 }\n",
        "src/user.rs": "use crate::inner;\npub fn f() { let t = inner::shapes::Thing { v: 1 }; }\n",
    })
    assert edges == [("instantiates", "f", "struct:Thing", "ast_new", "import")]


def test_a_binding_that_leads_nowhere_gets_no_edge(tmp_path: Path) -> None:
    """The control for the follow: ``use crate::Ghost`` binds ``lib.rs``, which
    neither declares nor passes on a ``Ghost``; and two files that pass a name
    to each other forever stop at the hop limit."""
    edges = _edges(tmp_path, {
        "src/lib.rs": "mod a;\nmod user;\npub use a::Loop;\n",
        "src/a.rs": "pub use crate::Loop;\n",
        "src/user.rs": (
            "use crate::Ghost;\nuse crate::Loop;\n"
            "pub fn f() { let g = Ghost { v: 1 }; let l = Loop { v: 1 }; }\n"
        ),
    })
    assert edges == []
