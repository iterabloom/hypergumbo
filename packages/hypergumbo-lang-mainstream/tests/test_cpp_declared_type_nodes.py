# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
"""A C++ class node is a class DEFINITION, and a union is a type (WI-rosog).

Until v21 every ``class_specifier`` minted a class symbol, body or not: a
forward declaration ``class Fwd;`` (at namespace scope or nested,
``class Impl;`` inside ``class Outer``), a ``friend class F;`` and an
elaborated type specifier in a parameter list (``void f(class X *p)``) each
became a ``class`` node beside the definition. Same-named ones in one file
tied in the stable id and were told apart by occurrence order only. A
``struct_specifier`` already needed its body; the class branch now does too.
A ``union_specifier`` with a body minted nothing: it is now a ``union`` with
its members as fields, as a struct is. A class the analyzed files never
define keeps ONE node, its first forward declaration
(``test_cpp_forward_declared_class.py``); these fixtures define their classes
unless a test says otherwise.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.ir import Symbol
from hypergumbo_lang_mainstream.cpp import analyze_cpp


def _symbols(root: Path, text: str, name: str = "a.hpp") -> list[Symbol]:
    root.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text)
    return [s for s in analyze_cpp(root).symbols if s.kind != "file"]


def _named(symbols: list[Symbol], kind: str, name: str) -> list[Symbol]:
    return [s for s in symbols if s.kind == kind and s.name == name]


def test_forward_declarations_mint_no_class(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, (
        "namespace ns {\n"
        "class Fwd;\n"
        "class Fwd;\n"
        "class Fwd { public: void run(); };\n"
        "template <typename T> class TF;\n"
        "}\n"
    ))
    fwd = _named(syms, "class", "Fwd")
    assert [s.span.start_line for s in fwd] == [4]
    # TF is defined nowhere: its forward declaration is its one node.
    assert [s.span.start_line for s in _named(syms, "class", "TF")] == [5]


def test_forward_declarations_leave_the_definition_id_alone(tmp_path: Path) -> None:
    body = "class Fwd { public: void run(); };\n"
    with_fwd = _symbols(tmp_path / "a", "class Fwd;\n" + body)
    without = _symbols(tmp_path / "b", "\n" + body)
    a = _named(with_fwd, "class", "Fwd")
    b = _named(without, "class", "Fwd")
    assert len(a) == len(b) == 1
    assert a[0].stable_id == b[0].stable_id


def test_nested_forward_declaration_mints_no_second_class(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, (
        "class Outer { class Impl; Impl* p; };\n"
        "class Outer::Impl { public: void go(); };\n"
    ))
    assert not _named(syms, "class", "Impl")
    assert [s.span.start_line for s in _named(syms, "class", "Outer::Impl")] == [2]
    assert _named(syms, "class", "Outer")
    assert _named(syms, "field", "Outer::p")


def test_elaborated_and_friend_specifiers_mint_no_class(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, (
        "void f(class X *p, class X *q) {}\n"
        "void g(class X &r) {}\n"
        "class H { friend class Y; int v; };\n"
        "class X {};\n"
        "class Y {};\n"
    ), name="a.cpp")
    assert [s.span.start_line for s in _named(syms, "class", "X")] == [4]
    assert [s.span.start_line for s in _named(syms, "class", "Y")] == [5]
    assert {s.name for s in syms if s.kind == "function"} == {"f", "g"}
    assert _named(syms, "class", "H")


def test_union_is_a_type_with_fields(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, (
        "namespace ns {\n"
        "union U { int a; float b; };\n"
        "struct S { int c; };\n"
        "union Fwd;\n"
        "}\n"
    ))
    unions = _named(syms, "union", "U")
    assert len(unions) == 1
    assert unions[0].qualified_name == "ns::U"
    assert unions[0].stable_id
    fields = {s.name for s in syms if s.kind == "field"}
    assert {"U::a", "U::b", "S::c"} <= fields
    assert not _named(syms, "union", "Fwd")
    assert _named(syms, "struct", "S")


def test_anonymous_union_mints_no_union(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, "struct S { union { int a; float b; }; int c; };\n")
    assert not [s for s in syms if s.kind == "union"]
    assert _named(syms, "field", "S::c")


def test_union_member_function_is_owned_by_the_union(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, "union U { int a; int get() { return a; } };\n")
    assert _named(syms, "union", "U")
    assert [s.name for s in syms if s.kind == "method"] == ["U::get"]


def test_every_elaborated_form_mints_no_class(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, (
        "template <typename T> struct V { T t; };\n"
        "struct N { class X *node; class X &ref(); };\n"
        "static class X x1;\n"
        "class X *make();\n"
        "typedef class X *XR;\n"
        "V<class X> v;\n"
        "int n = sizeof(class X);\n"
        "template class V<int>;\n"
        "void k(const class X *, class X &&r) {}\n"
        "class X {};\n"
    ), name="a.cpp")
    assert [s.span.start_line for s in _named(syms, "class", "X")] == [10]
    assert not _named(syms, "class", "V")
    assert _named(syms, "struct", "N")
    assert {s.name for s in syms if s.kind == "function"} >= {"k"}


def test_a_class_misparsed_around_a_macro_keeps_its_symbol(tmp_path: Path) -> None:
    """``class X MACRO : public B { .. }`` is parse recovery: the bodiless
    ``class X`` beside an ``ERROR`` is the only symbol the class has, and it
    is kept (WI-divus is the parse fix)."""
    syms = _symbols(tmp_path, (
        "class B {};\n"
        "class X ZMQ_FINAL : public B\n"
        "{\n"
        "  public:\n"
        "    X ();\n"
        "};\n"
    ))
    assert [s.span.start_line for s in _named(syms, "class", "X")] == [2]


def test_a_class_behind_an_alignment_macro_has_its_own_name(tmp_path: Path) -> None:
    """``class ALIGN_AS(64) X { .. }`` is the class ``X``: the grammar alone
    reads ``class ALIGN_AS`` declaring ``(64)``, and the macro in the class
    head is blanked before the parse that is kept."""
    syms = _symbols(tmp_path, "class ALIGN_AS(64) X {\n  int v;\n};\n")
    assert [s.name for s in syms if s.kind == "class"] == ["X"]


def test_a_class_head_split_by_branches_keeps_its_symbol(tmp_path: Path) -> None:
    """libzmq's atomic_counter.hpp spells the head of one class in two
    ``#if`` branches and its body after ``#endif``: each bodiless head is
    kept, as before (they are all the class has)."""
    syms = _symbols(tmp_path, (
        "#if defined(_MSC_VER)\n"
        "class __declspec(align(8)) atomic_counter_t\n"
        "#else\n"
        "class atomic_counter_t\n"
        "#endif\n"
        "{\n"
        "    int v;\n"
        "};\n"
    ))
    assert _named(syms, "class", "atomic_counter_t")
