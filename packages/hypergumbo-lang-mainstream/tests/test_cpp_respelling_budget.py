# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
"""A file's retried parses stay within a budget.

The C++ analyzer blanks attribute macros and class-head macros one at a time
and parses the whole file again after each, so a file with many of them that
no blanking repairs would cost spans times size. These tests count the parses
(a count, not a time, so a busy machine cannot fail them) and check that the
budget leaves the first repairs in place."""
from __future__ import annotations

from pathlib import Path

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
    text, best = cpp._cpp_respell_heads(parser, tree, source, source)  # type: ignore[arg-type]
    assert parser.parses <= 1 + 2 * 5
    left = cpp.cpp_misread_class_heads(best, source)
    assert 0 < left < cpp.cpp_misread_class_heads(tree, source)
    assert len(text) == len(source) and best.root_node.end_byte == len(source)


_DAMAGED = b"""\
class SOME_ATTR Held final {
  void F() { Run(); }
  void Run() {}
};
void Lock() MY_CAPABILITY_ACQUIRE() {
  for (int d = 0; Window depth = depths[d]; d++) { Use(depth); }
}
void g() { ) }
"""


def test_the_second_pass_parses_what_the_first_one_chose(monkeypatch: pytest.MonkeyPatch) -> None:
    """One parse, of the text chosen among the retries, gives the same tree."""
    analyzer = cpp.CppAnalyzer()
    monkeypatch.setattr(analyzer, "_respelled", {})
    parser = _CountingParser()
    source, first = analyzer.parse_source(parser, _DAMAGED)  # type: ignore[arg-type]
    assert source == _DAMAGED
    tried, parser.parses = parser.parses, 0
    again, second = analyzer.parse_source(parser, source)  # type: ignore[arg-type]
    assert tried > 2 and parser.parses == 1
    assert again == source
    assert str(second.root_node) == str(first.root_node)
    assert "SOME_ATTR" not in str(first.root_node.text) and "Held" in str(first.root_node.text)


def test_nothing_is_kept_of_a_file_outside_a_run(tmp_path: Path) -> None:
    (tmp_path / "a.cpp").write_bytes(_DAMAGED)
    analyzer = cpp.CppAnalyzer()
    names = {s.name for s in analyzer.analyze(tmp_path).symbols}
    assert {"Held::Run", "Lock"} <= names
    assert analyzer._respelled is None
    parser = _CountingParser()
    for _ in range(2):
        parser.parses = 0
        analyzer.parse_source(parser, _DAMAGED)  # type: ignore[arg-type]
        assert parser.parses > 1


def test_the_replaced_bytes_are_listed_by_run() -> None:
    assert cpp._cpp_replaced(b"abc\0ef", b"abc\0ef") == ()
    assert cpp._cpp_replaced(b"abcdef", b" bc  f") == ((0, b" "), (3, b"  "))


def test_a_class_head_read_right_copies_nothing() -> None:
    """``class K final {`` has the shape of a head with a macro: a file can
    hold thousands, and each would cost a copy of the file."""
    class _Text(bytes):
        slices = 0

        def __getitem__(self, at):  # type: ignore[no-untyped-def]
            _Text.slices += 1
            return super().__getitem__(at)

    source = _Text(b"void g() { ) }\n" + b"".join(b"class K%d final {};\n" % i for i in range(50)))
    parser = _CountingParser()
    tree = parser.parse(source)
    assert len(cpp._CPP_TWO_NAME_CLASS_HEAD.findall(source)) == 50
    text, best = cpp._cpp_respell_heads(parser, tree, source, source)  # type: ignore[arg-type]
    assert (text, best) == (source, tree) and _Text.slices == 0


def test_a_head_blanked_already_is_not_tried_again() -> None:
    """``class Held :;`` is misread with its macro blanked as with it."""
    source = b"class SOME_ATTR Held :;\n"
    text = source.replace(b"SOME_ATTR", b" " * 9)
    parser = _CountingParser()
    tree = parser.parse(text)
    assert cpp.cpp_misread_class_heads(tree, source) == 1
    assert cpp._cpp_respell_heads(parser, tree, text, source) == (text, tree)  # type: ignore[arg-type]
    assert parser.parses == 1
