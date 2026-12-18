# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
"""No function or method is named after a C++ keyword.

A statement macro written without its semicolon (``BEGIN_GUARD`` on a line of
its own, then ``if (ready) { .. }``) reads to tree-sitter-cpp as a function
definition whose return type is the macro and whose name is ``if``. That
minted a function ``if`` inside the method, and the calls in the if's body
were drawn from it. A definition named by a keyword now gives no symbol: its
calls are drawn from the enclosing function, as for any definition with no
honest name.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_lang_mainstream.cpp import analyze_cpp


def _run(tmp_path: Path, body: str) -> tuple[set[str], set[tuple[str, str]]]:
    (tmp_path / "a.cpp").write_text(
        "struct Pump { void Drain(); };\n"
        "void Pump::Drain() {\n"
        "  BEGIN_GUARD\n"
        f"  {body}\n"
        "  Finish();\n"
        "}\n"
    )
    result = analyze_cpp(tmp_path)
    by_id = {s.id: s.name for s in result.symbols}
    names = {s.name for s in result.symbols if s.kind in ("function", "method")}
    calls = {
        (by_id.get(e.src, e.src), e.dst.split(":")[-2])
        for e in result.edges if e.edge_type == "calls"
    }
    return names, calls


@pytest.mark.parametrize("keyword", ["if", "while", "switch", "for"])
def test_a_keyword_is_no_function_name(tmp_path: Path, keyword: str) -> None:
    head = {"for": "for (;;)", "switch": "switch (mode)"}.get(keyword, f"{keyword} (ready)")
    names, calls = _run(tmp_path, f"{head} {{ Refill(); }}")
    assert keyword not in names
    assert "Pump::Drain" in names
    assert ("Pump::Drain", "Refill") in calls
    assert ("Pump::Drain", "Finish") in calls


def test_an_ordinary_nested_misparse_name_is_unchanged(tmp_path: Path) -> None:
    """Control: a name that is no keyword keeps its symbol, as before."""
    names, _ = _run(tmp_path, "Helper (ready) { Refill(); }")
    assert "Helper" in names


def _members(tmp_path: Path, head: str, word: str = "operator") -> set[str]:
    (tmp_path / "a.cpp").write_text(
        "class Result {\n"
        " public:\n"
        f"  {head} {word} bool() const {{ return Check(); }}\n"
        "  bool Check() const;\n"
        "};\n"
    )
    return {s.name for s in analyze_cpp(tmp_path).symbols if s.kind == "method"}


@pytest.mark.parametrize("macro", ["EXPORT_IMPLICIT", "IMPLICIT", "ExportImplicit"])
def test_a_conversion_operator_behind_a_macro_is_named_as_one(tmp_path: Path, macro: str) -> None:
    """``EXPORT_IMPLICIT operator bool()``: the macro pushes ``operator`` into
    an ERROR and leaves ``bool`` as the name. It is ``operator bool``, the
    name it has without the macro (the control). A macro in capitals with an
    underscore is blanked before the parse; the others are named here."""
    assert "Result::operator bool" in _members(tmp_path, macro)
    assert "Result::bool" not in _members(tmp_path, macro)
    assert "Result::operator bool" in _members(tmp_path, "explicit")
    # Control: another word pushed out of the parse names no operator.
    assert _members(tmp_path, macro, "return") == set()


def test_a_statement_macro_read_as_a_nested_definition_is_no_function(tmp_path: Path) -> None:
    """``if CHECK_FAILED (rv) {`` and ``TRY_INSPECT(const int& x, Get(), ret) {``
    read as definitions inside the method: C++ has no nested functions, and a
    name in capitals there is the macro. No symbol; the calls are the method's."""
    names, calls = _run(tmp_path, "if CHECK_FAILED (rv) { Refill(); }")
    assert "CHECK_FAILED" not in names
    assert ("Pump::Drain", "Refill") in calls
    names, calls = _run(tmp_path, "TRY_INSPECT(const int& level, GetLevel()) { Refill(); }")
    assert "TRY_INSPECT" not in names
    assert ("Pump::Drain", "Refill") in calls
    names, calls = _run(tmp_path, "#ifdef GUARDED\n  if CHECK_FAILED (rv) { Refill(); }\n#endif")
    assert "CHECK_FAILED" not in names
    assert ("Pump::Drain", "Refill") in calls


def test_a_real_definition_that_damage_nests_keeps_its_name(tmp_path: Path) -> None:
    """An unclosed body puts the definitions after it in a ``compound_statement``:
    they are real, named as written, and so are a lambda and a local class's method."""
    (tmp_path / "a.cpp").write_text(
        "void Run() {\n  auto f = [](int a) { return a; };\n"
        "  struct Local { int Get() { return 1; } };\n}\n"
        # ``Open`` is never closed: ``Pump::Close`` and ``Size`` parse inside it.
        "void Open() {\n  if (ready) {\n    Start();\n  }\n"
        "bool Pump::Close(int aCode) { return Stop(); }\n"
        "int Size() const { return 1; }\n"
    )
    names = {s.name for s in analyze_cpp(tmp_path).symbols if s.kind in ("function", "method")}
    assert {"Open", "Pump::Close", "Size", "Run", "Local::Get"} <= names
