# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
"""A file's retried parses stay within a budget.

The C++ analyzer blanks attribute macros and class-head macros one at a time
and parses the whole file again after each, so a file with many of them that
no blanking repairs would cost spans times size. These tests count the parses
(a count, not a time, so a busy machine cannot fail them) and check that the
budget leaves the first repairs in place."""
from __future__ import annotations

import pytest
import tree_sitter
import tree_sitter_cpp

from hypergumbo_lang_mainstream import cpp


class _CountingParser:
    """A C++ parser that counts the bytes it is asked to parse."""

    def __init__(self) -> None:
        self._parser = tree_sitter.Parser(tree_sitter.Language(tree_sitter_cpp.language()))
        self.parses = 0

    def parse(self, source: bytes) -> tree_sitter.Tree:
        self.parses += 1
        return self._parser.parse(source)


def _unrepairable(count: int) -> bytes:
    """Functions whose statement macro takes a declaration, with a word of
    capitals beside a declarator: damage that no blanking removes."""
    return "".join(
        f"void g{i}() {{ TRY_IT(const auto& x{i}, Foo({i})); int y SOME_WORD_HERE z; }}\n"
        for i in range(count)
    ).encode()


def test_unrepairable_attribute_macros_are_retried_within_the_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _unrepairable(60)
    monkeypatch.setattr(cpp, "_CPP_RETRY_BYTES", 5 * len(source))
    parser = _CountingParser()
    tree = parser.parse(source)
    assert tree.root_node.has_error
    cpp._cpp_blank_attribute_macros(parser, tree, source)  # type: ignore[arg-type]
    assert parser.parses <= 2 + 5


def test_an_undamaged_file_is_not_parsed_again() -> None:
    source = b"const int MY_LIMIT_A = 1;\nint f() { return MY_LIMIT_A; }\n"
    parser = _CountingParser()
    tree = parser.parse(source)
    assert cpp._cpp_blank_attribute_macros(parser, tree, source) == (source, tree)  # type: ignore[arg-type]
    assert parser.parses == 1


def test_class_heads_are_retried_within_the_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    source = b"".join(b"class SOME_ATTR H%d final {\n  void F();\n};\n" % i for i in range(40))
    parser = _CountingParser()
    tree = parser.parse(source)
    monkeypatch.setattr(cpp, "_CPP_RETRY_BYTES", 5 * len(source))
    best = cpp._cpp_respell_heads(parser, tree, source, source)  # type: ignore[arg-type]
    assert parser.parses <= 1 + 2 * 5
    left = cpp.cpp_misread_class_heads(best, source)
    assert 0 < left < cpp.cpp_misread_class_heads(tree, source)
