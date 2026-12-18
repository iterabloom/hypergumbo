# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp_for_condition.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
"""A declaration as a for statement's condition no longer breaks the file.

C++ lets the condition of a ``for`` declare a variable (Gecko's
``ScreenHelperCocoa.mm``: ``for (size_t d = 0; NSWindowDepth depth =
depths[d]; d++)``). tree-sitter-cpp has no such rule: the statement is an
``ERROR`` and recovery runs on, so every function after it was lost. When a
parse has damage, the condition's type is blanked (``depth = depths[d]``, an
assignment the grammar reads), and the parse is kept only if it has less
damage. The bytes the analyzer reads are the file's own.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_lang_mainstream.cpp import analyze_cpp
from hypergumbo_lang_mainstream.cpp_for_condition import for_condition_respelling

_FILE = """\
#include "s.h"
void Before() { Helper(); }
void Screen::Refresh() {
  for (size_t d = 0; NSWindowDepth depth = depths[d]; d++) {
    Use(depth);
  }
}
void After() { Helper(); }
"""


def _functions(tmp_path: Path, name: str, text: str) -> dict[str, tuple[int, int]]:
    (tmp_path / name).write_text(text)
    result = analyze_cpp(tmp_path)
    return {
        s.name: (s.span.start_line, s.span.end_line)
        for s in result.symbols if s.kind in ("function", "method")
    }


@pytest.mark.parametrize("name", ["a.cpp", "a.mm"])
def test_a_function_after_a_declared_for_condition_is_kept(tmp_path: Path, name: str) -> None:
    functions = _functions(tmp_path, name, _FILE)
    assert functions.get("After") == (8, 8)
    assert functions.get("Screen::Refresh") == (3, 7)


def test_the_call_in_the_condition_and_the_body_are_kept(tmp_path: Path) -> None:
    (tmp_path / "a.cpp").write_text(_FILE)
    result = analyze_cpp(tmp_path)
    by_id = {s.id: s.name for s in result.symbols}
    calls = {
        (by_id.get(e.src), e.dst.split(":")[-2], e.line)
        for e in result.edges if e.edge_type == "calls"
    }
    assert ("Screen::Refresh", "Use", 5) in calls
    assert ("After", "Helper", 8) in calls


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(
            "for (int i = 0; ns::T<int, 2> const* x = v[i]; i++)",
            "for (int i = 0;                      x = v[i]; i++)", id="qualified template pointer",
        ),
        pytest.param(
            "for (;Foo& r = get();)", "for (;     r = get();)", id="reference, empty parts",
        ),
        pytest.param(
            "for (; A<B<int>> x = g();)", "for (;           x = g();)", id="closing >>",
        ),
        pytest.param(
            "for (; T y = e;) {}\nfor (; ns::x = c;) {}",
            "for (;   y = e;) {}\nfor (; ns::x = c;) {}", id="a qualified assignment stays beside it",
        ),
    ],
)
def test_the_condition_type_is_blanked(text: str, expected: str) -> None:
    assert for_condition_respelling(text.encode()) == expected.encode()


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("for (i = 0; x = v[i]; i++)", id="an assignment"),
        pytest.param("for (; a.b = c;)", id="a member assignment"),
        pytest.param("for (; *p = c;)", id="through a pointer"),
        pytest.param("for (; ns::x = c;)", id="a qualified assignment"),
        pytest.param("for (; T x{e};)", id="brace initialised"),
        pytest.param("for (; decltype(e) x = e;)", id="parenthesis in the type"),
        pytest.param("for (auto x : v)", id="range for"),
        pytest.param("// for (; T x = e;)\nint y;", id="in a comment"),
        pytest.param('s = "for (; T x = e;)";', id="in a string"),
        pytest.param("for (; T x = e;", id="unbalanced"),
        pytest.param("for x", id="no parenthesis"),
        pytest.param("while (T x = e) {}", id="no for at all"),
        pytest.param("int forx;", id="for inside a name"),
        pytest.param("for (; a.b c = e;)", id="a dot in the type"),
        pytest.param("for (; T x = e; i++; j)", id="three semicolons"),
        pytest.param("for (; x = (T y = 1);)", id="a declaration inside parentheses"),
        pytest.param("for (; p -> x = e;)", id="a member through a pointer"),
        pytest.param("for (; 2 x = e;)", id="a number first"),
        pytest.param("for (; T<U x = e;)", id="an unclosed angle"),
        pytest.param("for (; T> x = e;)", id="a stray angle"),
        pytest.param("for (; T a, b = e;)", id="a comma outside angles"),
    ],
)
def test_anything_else_is_left_as_written(text: str) -> None:
    assert for_condition_respelling(text.encode()) == text.encode()


def test_a_file_that_parses_is_not_respelled(tmp_path: Path) -> None:
    """Control: the respelling is tried only on a damaged parse, and a
    condition the grammar reads (``if (T x = e)``) is never touched."""
    text = "void f() { if (Widget* w = Get()) { w->Show(); } }\n"
    assert _functions(tmp_path, "a.cpp", text) == {"f": (1, 1)}
