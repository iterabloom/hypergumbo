# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/d_lang.py
"""WI-zabiv: a D callable's parameter types and ``this`` qualifiers are
stable-id inputs (scheme v21).

The D analyzer hashed a callable's parameter COUNT only, so ``f(int)`` /
``f(double)`` / ``f(int*)``, ``g(ref int)`` / ``g(int)``, ``h(int[])`` /
``h(int[3])`` and ``d()`` / ``d() const`` tied and were told apart only by the
occurrence split. Each parameter is now written to ``meta["parameters"]``
(its storage classes and type as written, a default, a variadic), and the id
is minted from it the way the C family and Nim mint theirs
(``overload_arity.node_declared_arity_stable_id``), a member function's
``const`` / ``immutable`` / ``inout`` / ``shared`` joining as qualifiers.

Tests run ``analyze_d`` (before the pipeline's occurrence split).
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_extended1.d_lang import analyze_d


def _symbols(tmp_path: Path, text: str):
    for old in tmp_path.iterdir():
        old.unlink()
    (tmp_path / "a.d").write_text(text)
    return analyze_d(tmp_path).symbols


def _ids(tmp_path: Path, text: str, name: str) -> list[str]:
    found = [s.stable_id for s in _symbols(tmp_path, text) if s.name == name]
    assert found, name  # reach
    return found


_OVERLOADS = """module a;
void f(int a) {}
void f(double a) {}
void f(int* a) {}
void g(ref int a) {}
void g(int a) {}
void h(int[] a) {}
void h(int[3] a) {}
struct S {
  void d() {}
  void d() const {}
  void e() immutable {}
}
"""


def test_overloads_by_type_storage_class_and_qualifier_do_not_tie(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, _OVERLOADS)
    for name, count in (("f", 3), ("g", 2), ("h", 2), ("S.d", 2)):
        ids = [s.stable_id for s in syms if s.name == name]
        assert len(ids) == count and len(set(ids)) == count, (name, ids)
    assert [s.stable_id for s in syms if s.name == "S.e"] != [
        s.stable_id for s in syms if s.name == "S.d"][:1]


def test_parameters_are_written_to_meta(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, (
        "void k(ref int a, const(char)[] b, int c = 1, int[] rest...) {}\n"
        "void v(int a, ...) {}\n"
        "void z() {}\n"
    ))
    meta = {s.name: (s.meta or {}).get("parameters") for s in syms}
    assert meta["k"] == [
        {"name": "a", "type": "ref int", "default": False},
        {"name": "b", "type": "const(char)[]", "default": False},
        {"name": "c", "type": "int", "default": True},
        {"name": "rest", "type": "int[]", "default": False, "variadic": True},
    ]
    assert meta["v"] == [
        {"name": "a", "type": "int", "default": False},
        {"name": "...", "type": None, "default": False, "variadic": True},
    ]
    assert meta["z"] == []


def test_layout_and_parameter_names_are_not_inputs(tmp_path: Path) -> None:
    """Controls: a parameter's name and the spacing of its type move no id."""
    one = _ids(tmp_path, "void f(int* a, ref  int b) {}\n", "f")
    other = _ids(tmp_path, "void f(int  *x,\n       ref int y) {}\n", "f")
    assert one == other
    # The type meta records is in the one spacing too.
    (f,) = [s for s in _symbols(tmp_path, "void f(int  *x, ref\n int y) {}\n") if s.name == "f"]
    assert [p["type"] for p in f.meta["parameters"]] == ["int*", "ref int"]


def test_a_callable_without_parameters_or_qualifiers_keeps_its_value(tmp_path: Path) -> None:
    """The value scheme v20 gave ``void z() {}`` in ``a.d`` (computed on the
    base commit): only callables with a parameter or a qualifier move."""
    ids = _ids(tmp_path, "void z() {}\n", "z")
    assert [sid.split(":", 1)[1] for sid in ids] == ["5789c13692fd92dd"]


def test_function_attributes_are_not_qualifiers(tmp_path: Path) -> None:
    """``@safe``, ``pure``, ``nothrow``, ``scope`` after the parameter list
    make no other overload: a zero-parameter method carrying only those keeps
    the value it had (control); ``const`` and ``shared const`` move it."""
    plain = _ids(tmp_path, "struct S { void d() {} }\n", "S.d")
    attributed = _ids(tmp_path, "struct S { void d() @safe pure nothrow scope {} }\n", "S.d")
    shared_const = _ids(tmp_path, "struct S { void d() shared const {} }\n", "S.d")
    const = _ids(tmp_path, "struct S { void d() const {} }\n", "S.d")
    assert plain == attributed
    assert len({plain[0], shared_const[0], const[0]}) == 3
