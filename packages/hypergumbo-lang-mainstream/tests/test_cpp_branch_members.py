# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
"""A C++ member, enumerator or file-scope variable inside ``#if`` is emitted
(WI-rivin part 1).

tree-sitter-cpp keeps a ``#ifdef A`` block of a class body, an enumerator
list or a file as a ``preproc_ifdef`` node holding its declarations. The
readers walked ``body.children`` only, so ``int x;`` under ``#ifdef A`` in
``struct Q`` gave no field, ``X = 1`` no enumerator, a file-scope ``int v``
(and every file-scope variable of an include-guarded header) no variable, a
``virtual`` member there no ``virtual_members`` entry, and a pure virtual
there did not make its class abstract. The same declarations outside a
branch were emitted. ``_cpp_branch_members`` / ``_cpp_in_scope`` read
through the blocks; every branch is read.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.ir import Symbol
from hypergumbo_lang_mainstream.cpp import analyze_cpp


def _symbols(root: Path, name: str, text: str) -> list[Symbol]:
    root.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text)
    return [s for s in analyze_cpp(root).symbols if s.kind != "file"]


def _names(symbols: list[Symbol], kind: str) -> set[str]:
    return {s.name for s in symbols if s.kind == kind}


def test_members_enumerators_and_variables_in_branches(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, "a.cpp", (
        "struct Q {\n"
        "#ifdef A\n"
        "  int x;\n"
        "#else\n"
        "  long x2;\n"
        "#endif\n"
        "  int y;\n"
        "};\n"
        "enum E {\n"
        "#ifdef A\n"
        "  X = 1,\n"
        "#endif\n"
        "  Z = 2\n"
        "};\n"
        "#ifdef A\n"
        "int v = 1;\n"
        "namespace n { int nv = 1; }\n"
        "#endif\n"
        "int w = 1;\n"
        "void f() {\n"
        "#ifdef A\n"
        "  int local = 1;\n"
        "#endif\n"
        "}\n"
    ))
    assert {"Q::x", "Q::x2", "Q::y", "E::X", "E::Z"} <= _names(syms, "field")
    assert _names(syms, "variable") == {"v", "nv", "w"}
    ids = [s.stable_id for s in syms]
    assert len(ids) == len(set(ids))


def test_a_guarded_header_declares_its_variables(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, "a.hpp", (
        "#ifndef A_HPP\n"
        "#define A_HPP\n"
        "extern int counter;\n"
        "static const int kMax = 5;\n"
        "#endif\n"
    ))
    assert _names(syms, "variable") == {"counter", "kMax"}


def test_dispatch_facts_and_abstractness_in_branches(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, "a.hpp", (
        "class G {\n"
        " public:\n"
        "#ifdef FAST\n"
        "  virtual void fast();\n"
        "  virtual void pure() = 0;\n"
        "  Repo* repo;\n"
        "#endif\n"
        "  void slow();\n"
        "};\n"
        "class Repo { public: void save(); };\n"
    ))
    g = next(s for s in syms if s.kind == "class" and s.name == "G")
    assert "fast" in (g.meta or {}).get("virtual_members", [])
    assert "abstract" in g.modifiers
    assert "G::repo" in _names(syms, "field")
    assert any(s.name == "G::pure" for s in syms)


def test_branch_members_keep_their_access(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, "a.hpp", (
        "class H {\n"
        "  int hidden;\n"
        "#ifdef A\n"
        " public:\n"
        "  int shown;\n"
        "#endif\n"
        "};\n"
    ))
    by_name = {s.name: s for s in syms if s.kind == "field"}
    assert by_name["H::hidden"].is_exported is False
    assert by_name["H::shown"].is_exported is True


def test_a_guarded_field_types_its_receiver(tmp_path: Path) -> None:
    (tmp_path / "a.cpp").write_text(
        "class Repo { public: void save() {} };\n"
        "class G {\n"
        " public:\n"
        "#ifdef FAST\n"
        "  Repo* repo;\n"
        "#endif\n"
        "  void run() { repo->save(); }\n"
        "};\n"
    )
    result = analyze_cpp(tmp_path)
    named = {s.id: s.name for s in result.symbols}
    assert [
        (named.get(e.dst), e.resolved_by) for e in result.edges if e.edge_type == "calls"
    ] == [("Repo::save", "receiver_type")]
