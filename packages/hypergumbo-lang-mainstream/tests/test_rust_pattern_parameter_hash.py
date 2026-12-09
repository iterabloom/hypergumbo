# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/rust.py
"""A Rust parameter written as a pattern hashes its type alone.

A Rust parameter is ``pattern: Type``. The shared names-first normalizer
takes a parameter's type to be the text after its FIRST ``:``, which for a
plain name (``p: Point``), a tuple (``(a, b): (i32, i32)``) and a shorthand
struct pattern (``Point { x, y }: Point``) is the separator. In a struct
pattern that binds a field to another name (``Point { x: px, y }: Point``)
the first ``:`` is the field's, and in a path-qualified pattern
(``foo::W(inner): foo::W``) it is the path's: ``fn f(Point { x: px, y }:
Point)`` hashed ``(px, y }: Point)``, so renaming ``px`` moved the id
(WI-dufoj, scheme v21; PR #2354 fixed the same cut for JS/TS patterns). Such
a pattern is now hashed through the stand-in name ``_``, so the normalizer
reads the type after the separator (the first ``:`` outside brackets that is
not part of a ``::``). Every other parameter is passed on as written: its
text, and its id, are what they were.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.ir import Symbol
from hypergumbo_lang_mainstream.rust import analyze_rust, normalize_rust_signature

_STRUCT = "pub struct Point { pub x: i32, pub y: i32 }\npub struct W(pub i32);\n"


def _f(root: Path, params: str) -> Symbol:
    root.mkdir(parents=True, exist_ok=True)
    (root / "lib.rs").write_text(_STRUCT + f"pub fn f({params}) -> i32 {{ 0 }}\n")
    return next(s for s in analyze_rust(root).symbols if s.name == "f")


@pytest.mark.parametrize(("left", "right"), [
    ("Point { x: px, y }: Point", "Point { x: qx, y }: Point"),
    ("Point { x: px, y }: Point", "p: Point"),
    ("Point { x: px, y: py }: Point", "Point { x, y }: Point"),
    ("crate::W(inner): crate::W", "crate::W(other): crate::W"),
    ("(Point { x: a, .. }, b): (Point, i32)", "(Point { x: c, .. }, d): (Point, i32)"),
])
def test_a_renamed_binding_moves_no_id(tmp_path: Path, left: str, right: str) -> None:
    first, second = _f(tmp_path / "a", left), _f(tmp_path / "b", right)
    assert first.stable_id is not None
    assert first.stable_id == second.stable_id


def test_the_type_still_moves_it(tmp_path: Path) -> None:
    assert _f(tmp_path / "a", "Point { x: px, y }: Point").stable_id != _f(
        tmp_path / "b", "W(px): W").stable_id


@pytest.mark.parametrize(("signature", "hashed"), [
    ("(Point { x: px, y }: Point) -> i32", "(Point)i32"),
    ("(&self, Point { x: px, y }: Point, z: std::io::Result<u8>)", "(Point,std::io::Result<u8>)"),
    ("(foo::Point { x: a, .. }: foo::Point)", "(foo::Point)"),
    ("((Point { x: a, .. }, b): (Point, i32))", "((Point, i32))"),
    ('(#[cfg(feature = "a:b")] Point { x: p, .. }: Point)', "(Point)"),
    # A bracket inside a string is no bracket.
    ('(#[cfg(feature = "a)")] Point { x: p, .. }: Point)', "(Point)"),
])
def test_a_pattern_is_hashed_by_its_type(signature: str, hashed: str) -> None:
    assert normalize_rust_signature(signature) == hashed


@pytest.mark.parametrize(("signature", "hashed"), [
    # Control: the forms whose first ``:`` is the separator, as before.
    ("(p: Point) -> i32", "(Point)i32"),
    ("(Point { x, y }: Point) -> i32", "(Point)i32"),
    ("(W(inner): W) -> i32", "(W)i32"),
    ("((a, b): (i32, i32))", "((i32, i32))"),
    ("([a, b]: [i32; 2])", "([i32; 2])"),
    ("(mut x: i32, y: impl Fn(i32) -> i32)", "(i32,impl Fn(i32) -> i32)"),
    ("(&self, x: &'a str)", "(&'a str)"),
])
def test_a_parameter_with_no_inner_colon_hashes_as_before(signature: str, hashed: str) -> None:
    assert normalize_rust_signature(signature) == hashed
