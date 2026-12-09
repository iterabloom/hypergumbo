# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/swift.py
"""A Swift type's sugar and its long form hash alike (WI-zagon part 2, decision C5).

``[T]`` is ``Array<T>``, ``T?`` is ``Optional<T>`` and ``[K: V]`` is
``Dictionary<K, V>``; each pair hashed apart until scheme v21. The owner
ruled the sugar canonical, so a long form is written as its sugar
(``_swift_sugared``) and the sugar's ids do not move. A type the file
declares under one of those names is the file's own and is not folded.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.identity_schemes import STABLE_ID_PREFIX
from hypergumbo_lang_mainstream.swift import _swift_sugared, analyze_swift


def _id(tmp_path: Path, tag: str, source: str, name: str) -> list[str | None]:
    root = tmp_path / tag
    root.mkdir()
    (root / "a.swift").write_text(source)
    return [s.stable_id for s in analyze_swift(root).symbols if s.name == name]


_PAIRS = [
    ("array", "struct S { func f(x: Array<Int>) {} }", "struct S { func f(x: [Int]) {} }", "S.f"),
    ("optional", "struct S { func f(x: Optional<Int>) {} }", "struct S { func f(x: Int?) {} }", "S.f"),
    ("dictionary", "struct S { func f(x: Dictionary<String, Int>) {} }",
     "struct S { func f(x: [String: Int]) {} }", "S.f"),
    ("qualified", "struct S { func f(x: Swift.Optional<Int>) {} }",
     "struct S { func f(x: Int?) {} }", "S.f"),
    ("nested", "struct S { func f(x: Optional<Array<Dictionary<String, Int>>>) {} }",
     "struct S { func f(x: [[String: Int]]?) {} }", "S.f"),
    ("function-type", "struct S { func f(x: Optional<() -> Void>) {} }",
     "struct S { func f(x: (() -> Void)?) {} }", "S.f"),
    ("return", "struct S { func f() -> Optional<Int> { nil } }",
     "struct S { func f() -> Int? { nil } }", "S.f"),
    ("field", "struct S { var v: Array<Int> = [] }", "struct S { var v: [Int] = [] }", "S.v"),
    ("property", "struct S { var p: Optional<Int> { nil } }",
     "struct S { var p: Int? { nil } }", "S.p"),
    ("requirement", "protocol P { func m(x: Dictionary<Int, Int>) }",
     "protocol P { func m(x: [Int: Int]) }", "P.m"),
]


@pytest.mark.parametrize(("long", "sugar", "name"), [p[1:] for p in _PAIRS],
                         ids=[p[0] for p in _PAIRS])
def test_the_long_form_hashes_as_its_sugar(
    tmp_path: Path, long: str, sugar: str, name: str,
) -> None:
    a = _id(tmp_path, "long", long + "\n", name)
    b = _id(tmp_path, "sugar", sugar + "\n", name)
    assert len(a) == 1 and a[0] is not None, a
    assert a == b


def test_the_sugar_keeps_its_id(tmp_path: Path) -> None:
    """Control: the reader's sw_a ``f(x: [Int])`` at ``a.swift``."""
    ids = _id(tmp_path, "c", "struct S {\n    func f(x: [Int]) {}\n}\n", "S.f")
    assert ids == [f"{STABLE_ID_PREFIX}5a68d6d12dcd8658"]


def test_a_declared_optional_is_not_folded(tmp_path: Path) -> None:
    head = "struct Optional<T> {}\n"
    own = _id(tmp_path, "own", head + "struct S { func f(x: Optional<Int>) {} }\n", "S.f")
    std = _id(tmp_path, "std", head + "struct S { func f(x: Int?) {} }\n", "S.f")
    assert own != std


@pytest.mark.parametrize(("text", "expected"), [
    ("Optional<any P>", "(any P)?"),
    ("Optional<A & B>", "(A & B)?"),
    ("Optional<Optional<Int>>", "Int??"),
    ("Array<Int>.Index", "[Int].Index"),
    ("Foo.Array<Int>", "Foo.Array<Int>"),
    ("MyArray<Int>", "MyArray<Int>"),
    ("Array<Int, Int>", "Array<Int, Int>"),
    ("Array<Optional<Int>, Int>", "Array<Int?, Int>"),
    ("Array<", "Array<"),
    ("Array<Int)", "Array<Int)"),
])
def test_the_rewrite(text: str, expected: str) -> None:
    assert _swift_sugared(text) == expected
