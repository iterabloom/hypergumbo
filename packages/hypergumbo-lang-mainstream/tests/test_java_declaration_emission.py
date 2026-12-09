# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/java.py
"""Java varargs record components and annotation types emit symbols (history: WI-sikab).

- A varargs record component (``record R(int a, String... xs)``) is a
  ``spread_parameter`` node, and a field like any other component: ``R.xs``
  beside ``R.a``.
- An annotation type (``@interface Ann { int v() default 1; }``) is emitted
  as an interface (``annotation_type_declaration``) and its elements
  (``annotation_type_element_declaration``) as methods.

Each test has a control: emitting these moves no other symbol's name or
stable id.
"""

from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.java import analyze_java


def _symbols(tmp_path: Path, source: str, name: str = "A.java") -> dict[str, object]:
    (tmp_path / name).write_text(source)
    return {s.name: s for s in analyze_java(tmp_path).symbols}


def test_a_varargs_record_component_is_a_field(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, "package p;\n"
                    "record R(int a, @Deprecated String... xs) {}\n"
                    "record S(java.util.List<String>... ys) {}\n")
    assert syms["R"].kind == "record"
    xs = syms["R.xs"]
    assert xs.kind == "field"
    # A varargs component's field is of the array type (JLS 8.10.1).
    assert xs.signature == "String[]"
    assert xs.qualified_name == "p.R.xs"
    assert xs.modifiers == ["private", "final"]
    assert xs.meta["decorators"][0]["name"] == "Deprecated"
    assert xs.stable_id is not None
    assert syms["S.ys"].signature == "java.util.List<String>[]"
    # Control: the plain component is a field of its own type.
    assert syms["R.a"].kind == "field"
    assert syms["R.a"].signature == "int"


def test_a_varargs_component_moves_no_sibling_id(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    with_varargs = _symbols(tmp_path / "a", "package p;\nrecord R(int a, String... xs) {}\n", "R.java")
    without = _symbols(tmp_path / "b", "package p;\nrecord R(int a) {}\n", "R.java")
    assert "R.xs" in with_varargs and "R.xs" not in without
    assert with_varargs["R.a"].stable_id == without["R.a"].stable_id


_ANNOTATIONS = """package p;

@interface Ann {
    int v() default 1;
    String[] s();
    Class<?> k() default Object.class;
}

@interface Other { int v(); }

@interface Tag {
    class Nested {}
}

class Holder {
    @interface Inner { int w(); }
}

@Ann(v = 2)
class User {
    int v() { return 1; }
}
"""


def test_an_annotation_type_and_its_elements_are_symbols(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, _ANNOTATIONS)
    ann = syms["Ann"]
    # An annotation type is an interface (JLS 9.6).
    assert ann.kind == "interface"
    assert ann.qualified_name == "p.Ann"
    v = syms["Ann.v"]
    assert v.kind == "method"
    assert v.signature == "() int"
    assert v.qualified_name == "p.Ann.v"
    assert v.meta["parameters"] == []
    # A member of an annotation type is implicitly public (JLS 9.6).
    assert v.is_exported is True
    assert v.stable_id is not None
    assert syms["Ann.s"].signature == "() String[]"
    assert syms["Ann.k"].signature == "() Class<?>"
    # Nested in a class, the annotation type and its element carry the class.
    assert syms["Holder.Inner"].kind == "interface"
    assert syms["Holder.Inner.w"].qualified_name == "p.Holder.Inner.w"


def test_same_named_elements_of_two_annotation_types_do_not_tie(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, _ANNOTATIONS)
    ids = {syms["Ann.v"].stable_id, syms["Other.v"].stable_id, syms["User.v"].stable_id}
    assert len(ids) == 3


def test_an_annotation_type_resolves_its_uses(tmp_path: Path) -> None:
    (tmp_path / "A.java").write_text(_ANNOTATIONS)
    result = analyze_java(tmp_path)
    by_name = {s.name: s for s in result.symbols}
    decorated = [e for e in result.edges
                 if e.edge_type == "decorated_by" and e.src == by_name["User"].id]
    assert [e.dst for e in decorated] == [by_name["Ann"].id]


def test_what_emitted_before_keeps_its_name_and_id(tmp_path: Path) -> None:
    """Control: a class nested in an annotation type keeps the name (and so
    the id) it would have without it (``Nested``, not ``Tag.Nested``): the
    annotation type is no ancestor to it. A method of a plain class with an
    element's name has the id it has in a file with no annotation type."""
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    with_ann = _symbols(tmp_path / "a", _ANNOTATIONS)
    plain = _symbols(tmp_path / "b", "package p;\n\nclass Tag2 {}\n\nclass User {\n"
                     "    int v() { return 1; }\n}\n")
    assert "Nested" in with_ann and "Tag.Nested" not in with_ann
    assert with_ann["User.v"].stable_id == plain["User.v"].stable_id
