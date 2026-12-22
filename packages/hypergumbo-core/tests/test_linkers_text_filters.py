# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the linker docstring/comment masker."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from hypergumbo_core.linkers import _text_filters
from hypergumbo_core.linkers._text_filters import (
    js_ts_language_from_path,
    mask_doc_regions,
)


@pytest.fixture(autouse=True)
def _clear_parser_cache():
    """Each test gets a fresh parser cache so monkeypatching takes effect."""
    _safe_clear = getattr(_text_filters._get_parser, "cache_clear", lambda: None)
    _safe_clear()
    yield
    # `_get_parser` may have been monkeypatched out; restore-then-clear is fine.
    _safe_clear = getattr(_text_filters._get_parser, "cache_clear", lambda: None)
    _safe_clear()


def _has_pattern(text: str, needle: str) -> bool:
    return needle in text


# --- Python docstrings ---

def test_python_module_docstring_is_masked():
    src = '"""producer.send(\'topic\', msg)"""\nx = 1\n'
    out = mask_doc_regions(src, "python")
    assert not _has_pattern(out, "producer.send")
    # The "x = 1" payload survives.
    assert _has_pattern(out, "x = 1")


def test_python_function_docstring_is_masked():
    src = (
        "def f():\n"
        "    \"\"\"call producer.send('topic') here\"\"\"\n"
        "    return 1\n"
    )
    out = mask_doc_regions(src, "python")
    assert not _has_pattern(out, "producer.send")
    assert _has_pattern(out, "return 1")


def test_python_class_docstring_is_masked():
    src = (
        "class C:\n"
        "    \"\"\"consumer.subscribe(['topic'])\"\"\"\n"
        "    a = 1\n"
    )
    out = mask_doc_regions(src, "python")
    assert not _has_pattern(out, "consumer.subscribe")
    assert _has_pattern(out, "a = 1")


def test_python_regular_string_literal_is_not_masked():
    src = "query = \"SELECT * FROM producer.send WHERE x = 1\"\n"
    out = mask_doc_regions(src, "python")
    assert _has_pattern(out, "producer.send")


def test_python_non_first_string_is_not_treated_as_docstring():
    src = "x = 1\n\"producer.send('y')\"\n"
    out = mask_doc_regions(src, "python")
    assert _has_pattern(out, "producer.send")


def test_python_module_docstring_after_spdx_comment_is_masked():
    # Tree-sitter Python lists comments as named children, so a leading
    # SPDX/license header would otherwise displace the docstring out of
    # the "first named child" position. The rule must skip leading
    # comments — every file in this repo starts this way.
    src = (
        "# SPDX-License-Identifier: AGPL-3.0-or-later\n"
        '"""Module that documents producer.send(\'topic\') in prose."""\n'
        "x = 1\n"
    )
    out = mask_doc_regions(src, "python")
    assert not _has_pattern(out, "producer.send")
    assert _has_pattern(out, "x = 1")


def test_python_module_docstring_after_multiple_leading_comments_is_masked():
    src = (
        "# SPDX-License-Identifier: AGPL-3.0-or-later\n"
        "# Copyright 2026 Iterabloom\n"
        "# Author: nobody\n"
        '"""Calls consumer.subscribe([\'topic\']) at startup."""\n'
        "y = 2\n"
    )
    out = mask_doc_regions(src, "python")
    assert not _has_pattern(out, "consumer.subscribe")
    assert _has_pattern(out, "y = 2")


def test_python_string_after_leading_comment_and_statement_is_not_docstring():
    # If a real statement appears before the string, the string is no
    # longer a positional docstring even with a leading comment.
    src = (
        "# header\n"
        "x = 1\n"
        "\"producer.send('y')\"\n"
    )
    out = mask_doc_regions(src, "python")
    assert _has_pattern(out, "producer.send")


def test_python_comment_is_masked():
    src = "x = 1  # producer.send('topic')\n"
    out = mask_doc_regions(src, "python")
    assert not _has_pattern(out, "producer.send")
    assert _has_pattern(out, "x = 1")


def test_python_newlines_preserved_for_line_stability():
    src = (
        '"""line1\nline2 with producer.send("x")\nline3"""\n'
        "y = 1\n"
    )
    out = mask_doc_regions(src, "python")
    assert out.count("\n") == src.count("\n")
    assert _has_pattern(out, "y = 1")
    assert not _has_pattern(out, "producer.send")


# --- JavaScript / TypeScript ---

def test_javascript_line_comment_is_masked():
    src = (
        "// producer.send('topic', msg)\n"
        "const x = 1;\n"
    )
    out = mask_doc_regions(src, "javascript")
    assert not _has_pattern(out, "producer.send")
    assert _has_pattern(out, "const x = 1")


def test_javascript_block_comment_is_masked():
    src = "/* call sqs.send_message here */\nconst x = 1;\n"
    out = mask_doc_regions(src, "javascript")
    assert not _has_pattern(out, "sqs.send_message")
    assert _has_pattern(out, "const x = 1")


def test_javascript_template_literal_is_not_masked():
    src = "const t = `producer.send('x')`;\n"
    out = mask_doc_regions(src, "javascript")
    assert _has_pattern(out, "producer.send")


# --- Java ---

def test_java_javadoc_block_comment_is_masked():
    src = (
        "/**\n"
        " * Calls producer.send('topic', msg) at startup.\n"
        " */\n"
        "class C {}\n"
    )
    out = mask_doc_regions(src, "java")
    assert not _has_pattern(out, "producer.send")
    assert _has_pattern(out, "class C")


# --- Failure modes (fail-closed: return content unchanged) ---

def test_unknown_language_returns_unchanged():
    src = "// pattern producer.send('x')\n"
    out = mask_doc_regions(src, "not-a-real-language")
    assert out == src


def test_empty_language_returns_unchanged():
    src = "/* pattern producer.send */"
    assert mask_doc_regions(src, None) == src
    assert mask_doc_regions(src, "") == src
    assert mask_doc_regions(src, "unknown") == src


def test_empty_content_returns_empty():
    assert mask_doc_regions("", "python") == ""


def test_syntax_error_does_not_crash_and_masks_what_it_can():
    src = (
        '"""docstring with producer.send"""\n'
        "def broken(:\n"  # syntax error
        "x = 1\n"
    )
    out = mask_doc_regions(src, "python")
    # Mask succeeded for the docstring, did not crash on the broken def.
    assert not _has_pattern(out, "producer.send")


def test_string_literals_too_kwarg_masks_everything():
    src = "query = \"producer.send('x')\"\n"
    out = mask_doc_regions(src, "python", mask_string_literals_too=True)
    assert not _has_pattern(out, "producer.send")


def test_no_doc_regions_returns_content_unchanged():
    src = "x = 1\ny = 2\n"
    out = mask_doc_regions(src, "python")
    assert out == src


def test_parser_unavailable_falls_through(monkeypatch):
    # When the parser factory returns None (e.g., grammar import failed),
    # the masker must return content unchanged.
    monkeypatch.setattr(_text_filters, "_get_parser", lambda lang: None)
    src = "// producer.send('x')\nconst x = 1;\n"
    out = mask_doc_regions(src, "javascript")
    assert out == src


def test_get_parser_handles_grammar_load_exception(monkeypatch):
    def _broken(_):
        raise RuntimeError("simulated grammar load failure")

    monkeypatch.setattr(
        "tree_sitter_language_pack.get_language", _broken
    )
    _text_filters._get_parser.cache_clear()
    # Should not raise; should return None.
    assert _text_filters._get_parser("python") is None


# --- Helpers ---

def test_language_from_path_known_extensions():
    from pathlib import Path

    from hypergumbo_core.linkers._text_filters import language_from_path

    assert language_from_path(Path("a.py")) == "python"
    assert language_from_path(Path("a.js")) == "javascript"
    assert language_from_path(Path("a.ts")) == "typescript"
    assert language_from_path(Path("a.tsx")) == "tsx"
    assert language_from_path(Path("a.java")) == "java"
    assert language_from_path(Path("a.unknown")) is None


def test_read_masked_source_masks_python_docstring(tmp_path):
    from hypergumbo_core.linkers._text_filters import read_masked_source

    f = tmp_path / "x.py"
    f.write_text('"""contains producer.send(\'x\') here"""\nx = 1\n')
    out = read_masked_source(f)
    assert "producer.send" not in out
    assert "x = 1" in out


def test_read_masked_source_unknown_extension_returns_unchanged(tmp_path):
    from hypergumbo_core.linkers._text_filters import read_masked_source

    f = tmp_path / "x.unknown"
    text = "// producer.send('x')\nfoo bar baz\n"
    f.write_text(text)
    assert read_masked_source(f) == text


def test_read_masked_source_explicit_language_overrides(tmp_path):
    from hypergumbo_core.linkers._text_filters import read_masked_source

    f = tmp_path / "x.unknown"
    f.write_text("// producer.send('x')\nconst y = 1;\n")
    out = read_masked_source(f, language="javascript")
    assert "producer.send" not in out


def test_js_ts_language_from_path_analyzer_parity():
    """INV-tofun: synthetic stand-ins must carry the same language the JS/TS
    analyzer assigns to non-linker symbols in the same file.

    The analyzer (``hypergumbo_lang_mainstream.js_ts._get_language_for_file``)
    maps ``.ts``/``.tsx``/``.mts``/``.cts`` to ``typescript`` and everything
    else to ``javascript``. This helper mirrors that mapping exactly; the
    values are asserted directly rather than via a cross-package import so the
    test still passes when hypergumbo-core is exercised in isolation by CI.
    WI-komum added ``.mts``/``.cts``: the helper said ``javascript`` for them
    while the analyzer (and INV-tofun's statement) say ``typescript``.
    """
    assert js_ts_language_from_path(Path("events.ts")) == "typescript"
    assert js_ts_language_from_path(Path("events.tsx")) == "typescript"
    assert js_ts_language_from_path(Path("events.mts")) == "typescript"
    assert js_ts_language_from_path(Path("events.cts")) == "typescript"
    assert js_ts_language_from_path(Path("EVENTS.MTS")) == "typescript"
    assert js_ts_language_from_path(Path("events.js")) == "javascript"
    assert js_ts_language_from_path(Path("events.jsx")) == "javascript"
    # Extensions outside the TypeScript set fall to javascript, matching the
    # analyzer's else-branch (parity over independent "correctness").
    assert js_ts_language_from_path(Path("events.mjs")) == "javascript"
    assert js_ts_language_from_path(Path("events.cjs")) == "javascript"


class _IndexedChildForbidden:
    """A node stand-in whose ``child(i)`` is forbidden.

    WI-kakov: tree-sitter's ``Node.child(i)`` walks the siblings from the
    start, so ``for i in range(child_count): child(i)`` is O(k^2) in a node's
    child count. A binary file parsed as JavaScript yields ERROR nodes wide
    enough that crypto-flow-linker never finished on nextjs (py-spy: 98% of
    its samples in tree-sitter's sibling iteration). The walk must take each
    node's children in one ``children`` call.
    """

    def __init__(self, ntype: str, start: int, end: int, children=()) -> None:
        self.type = ntype
        self.start_byte = start
        self.end_byte = end
        self.children = list(children)
        self.child_count = len(self.children)
        self.parent = None

    def child(self, i: int):  # pragma: no cover - reaching it is the failure
        raise AssertionError("O(i) indexed child access in the mask walk")

    def walk(self) -> "_StandInCursor":
        return _StandInCursor(self)


class _StandInCursor:
    """The few ``TreeCursor`` moves the mask walk makes, over stand-in nodes."""

    def __init__(self, root: _IndexedChildForbidden) -> None:
        self._path: list[tuple[_IndexedChildForbidden, int]] = [(root, 0)]

    @property
    def node(self) -> _IndexedChildForbidden:
        return self._path[-1][0]

    def goto_first_child(self) -> bool:
        if not self.node.children:
            return False
        self._path.append((self.node.children[0], 0))
        return True

    def goto_next_sibling(self) -> bool:
        if len(self._path) == 1:
            return False
        parent = self._path[-2][0]
        index = self._path[-1][1] + 1
        if index >= len(parent.children):
            return False
        self._path[-1] = (parent.children[index], index)
        return True

    def goto_parent(self) -> bool:
        if len(self._path) == 1:
            return False
        self._path.pop()
        return True


def test_mask_walk_never_indexes_a_child():
    from hypergumbo_core.linkers._text_filters import _collect_mask_ranges

    root = _IndexedChildForbidden("program", 0, 40, [
        _IndexedChildForbidden("comment", 0, 5),
        _IndexedChildForbidden("expression_statement", 6, 30, [
            _IndexedChildForbidden("identifier", 6, 9),
            _IndexedChildForbidden("comment", 10, 20),
        ]),
        _IndexedChildForbidden("string", 31, 40),
    ])
    assert sorted(_collect_mask_ranges(root, "javascript", False)) == [
        (0, 5), (10, 20),
    ]
    assert sorted(_collect_mask_ranges(root, "javascript", True)) == [
        (0, 5), (10, 20), (31, 40),
    ]


def test_mask_walk_matches_a_children_walk_on_real_trees():
    """The cursor walk finds the ranges a plain recursive walk over
    ``children`` finds, on trees with comments, strings and errors."""
    from hypergumbo_core.linkers._text_filters import (
        _DOC_COMMENT_TYPES,
        _collect_mask_ranges,
        _get_parser,
    )

    def by_children(node, strings: bool) -> list[tuple[int, int]]:
        if node.type in _DOC_COMMENT_TYPES or (strings and node.type == "string"):
            return [(node.start_byte, node.end_byte)]
        return [r for child in node.children for r in by_children(child, strings)]

    sources = {
        "cpp": b"// a\n/* b */ int f(const char* s = \"x\") { return 1; /* c */ }\n#if 0\n@@ ]]\n",
        "javascript": b"/** d */ const a = `t ${'s' /* e */}`; // f\n)))( '\\x00'",
    }
    for language, source in sources.items():
        root = _get_parser(language).parse(source).root_node
        for strings in (False, True):
            assert sorted(_collect_mask_ranges(root, language, strings)) == sorted(
                by_children(root, strings)
            )


def test_mask_blanks_every_byte_of_a_range_but_newlines():
    src = "int x; /* é\r\n\tdone */ int y;\n"
    out = mask_doc_regions(src, "c")
    # "/* é\r" is 6 bytes and "\tdone */" is 8: every byte a space, the
    # newline kept.
    assert out == "int x; " + " " * 6 + "\n" + " " * 8 + " int y;\n"
    assert len(out.encode()) == len(src.encode())


def test_read_masked_source_without_a_needle_skips_the_parse(tmp_path, monkeypatch):
    """A file holding none of ``needles`` reads as "" and is not parsed, and
    the read is still counted for the linker's ``files_analyzed``."""
    from hypergumbo_core.linkers._text_filters import (
        read_masked_source,
        reset_active_read_log,
        set_active_read_log,
    )

    f = tmp_path / "a.c"
    f.write_text("/* InstanceMethod */ int main(void) { return 0; }\n")
    log: set[str] = set()
    token = set_active_read_log(log)
    try:
        monkeypatch.setattr(_text_filters, "mask_doc_regions", _forbidden_mask)
        assert read_masked_source(f, needles=("napi_create_function",)) == ""
    finally:
        reset_active_read_log(token)
    assert log == {str(f)}


def test_read_masked_source_with_a_needle_masks_as_before(tmp_path):
    from hypergumbo_core.linkers._text_filters import read_masked_source

    f = tmp_path / "a.c"
    f.write_text("/* InstanceMethod */ int main(void) { return 0; }\n")
    masked = read_masked_source(f, needles=("InstanceMethod", "StaticMethod"))
    assert masked == read_masked_source(f)
    assert "InstanceMethod" not in masked


def _forbidden_mask(*args, **kwargs):  # pragma: no cover - reaching it is the failure
    raise AssertionError("parsed a file that holds no needle")
