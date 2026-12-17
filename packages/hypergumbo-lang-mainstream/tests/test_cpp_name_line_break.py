# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
"""A qualified name broken over lines is named as if written on one line.

Gecko formats long out-of-line definitions as ``LongClass::\\n    LongClass()``.
The name was the declarator's raw text, newline and indent included, so the
constructor was ``LongClass::\\n    LongClass``: no lookup by ``LongClass::
LongClass`` found it, and the id carried the line break. A line break in a
name is now dropped with the whitespace around it, leaving one space only
between two words; a name written on one line keeps every byte it had, so
no other id moves.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_lang_mainstream.cpp import analyze_cpp


def _names(tmp_path: Path, source: str) -> set[str]:
    (tmp_path / "a.cpp").write_text(source)
    return {s.name for s in analyze_cpp(tmp_path).symbols if s.kind in ("function", "method")}


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "class LongName { LongName(); };\nLongName::\n    LongName() {}\n",
            "LongName::LongName", id="break after ::",
        ),
        pytest.param(
            "namespace ns { struct C { void f(); }; }\nns::C\n    ::f() {}\n",
            "ns::C::f", id="break before ::",
        ),
        pytest.param(
            "template <class T, class U> struct M { void put(); };\n"
            "template <> void M<int,\n    long>::put() {}\n",
            "M<int, long>::put", id="break inside template arguments",
        ),
        pytest.param(
            "struct C { operator bool(); };\nC::\n  operator bool() { return true; }\n",
            "C::operator bool", id="conversion operator",
        ),
        pytest.param(
            "struct C { void operator()(); };\nvoid C::operator\n  ()() {}\n",
            "C::operator()", id="call operator",
        ),
        pytest.param("struct D { ~D(); };\nD::~\n  D() {}\n", "D::~D", id="destructor"),
        pytest.param(
            "struct C { void operator delete(void*); };\nvoid C::operator\n  delete(void*) {}\n",
            "C::operator delete", id="break between two words",
        ),
    ],
)
def test_a_line_break_in_a_qualified_name_is_read_as_one_line(
    tmp_path: Path, source: str, expected: str,
) -> None:
    names = _names(tmp_path, source)
    assert expected in names
    assert not any("\n" in n for n in names)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("struct A { void put(); };\nvoid A :: put() {}\n", "A :: put", id="spaces around ::"),
        pytest.param("struct A { void put(); };\nvoid A\t::put() {}\n", "A\t::put", id="a tab before ::"),
    ],
)
def test_a_name_on_one_line_keeps_its_spelling(tmp_path: Path, source: str, expected: str) -> None:
    """Control: whitespace with no line break is not touched, so ids of names
    written on one line do not move."""
    assert expected in _names(tmp_path, source)
