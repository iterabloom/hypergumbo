# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/fingerprint.py
"""The fingerprint post-pass works one file at a time, and repeats no work
within a file.

WHY THIS FILE EXISTS. On a bundled or minified JavaScript file (a vendored
React, a source-map test bundle) every symbol sits on one line or a few, so
every symbol's span maps to the same bytes and the same located subtree. A
pass that splits the file into lines and walks that subtree once per symbol
costs symbols times file size on such a file, and one that keeps every
file's parse tree alive until it ends holds all of them in memory at once.
So the pass keeps one line table per file, computes each distinct line range
once, and frees a file's tree before the next file is parsed.

WHAT THESE TESTS PROTECT. A fingerprint is output data, so the pass may only
get faster: every value is compared with a reference copy of the plain
per-symbol algorithm (kept here, not imported). The two speed rules and the
memory rule are pinned directly, each with a control that shows the probe can
fail.
"""
from __future__ import annotations

import gc
import weakref
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from hypergumbo_core import fingerprint as fp_mod
from hypergumbo_core.fingerprint import (
    _content_byte_range,
    _LineTable,
    _parse_tree_sitter,
    _tree_sitter_context_fingerprint,
    compute_symbol_fingerprint,
    stamp_symbol_fingerprints,
)
from hypergumbo_core.ir import Span


def _reference_byte_range(
    source: bytes, start_line: int, end_line: int,
) -> tuple[int, int] | None:
    """The per-symbol ``splitlines`` algorithm, verbatim in behavior."""
    lines = source.splitlines(keepends=True)
    if start_line <= 0 or end_line < start_line or start_line > len(lines):
        return None
    start_idx = start_line - 1
    end_idx = min(end_line, len(lines))
    prefix = sum(len(line) for line in lines[:start_idx])
    chunk = b"".join(lines[start_idx:end_idx])
    stripped_lead = len(chunk) - len(chunk.lstrip(b" \t\r\n"))
    stripped_chunk = chunk.strip(b" \t\r\n")
    if not stripped_chunk:
        return None
    start_byte = prefix + stripped_lead
    return start_byte, start_byte + len(stripped_chunk)


def _reference_fingerprint(language: str, start: int, end: int, source: bytes) -> str | None:
    """One-shot: parse, map lines to bytes per symbol, locate and hash."""
    tree = _parse_tree_sitter(language, source)
    assert tree is not None
    byte_range = _reference_byte_range(source, start, end)
    if byte_range is None:
        return None
    return _tree_sitter_context_fingerprint(tree, source, *byte_range)


# A minified bundle: everything on one line, functions nested in functions.
_MINIFIED = (
    b'!function(e){var t={};function n(r){if(t[r])return t[r].exports;'
    b'var o=t[r]={i:r,l:!1,exports:{}};return e[r].call(o.exports,o,o.exports,n),'
    b'o.l=!0,o.exports}n.m=e,n.c=t,n.d=function(e,t,r){n.o(e,t)||'
    b'Object.defineProperty(e,t,{enumerable:!0,get:r})}}([function(e,t){'
    b'e.exports=function(a){return a+1}}]);\n'
)

# Ordinary source: nested functions, a class, comments, CRLF and a lone CR.
_NESTED = (
    b"// header comment\n"
    b"function outer(a) {\r\n"
    b"  /* inner block */\n"
    b"  function inner(b) {\n"
    b"    return b * 2;\n"
    b"  }\n"
    b"  return inner(a);\r"
    b"}\n"
    b"\n"
    b"class Box {\n"
    b"  get(x) { return x; }\n"
    b"  put(y) { this.y = y; }\n"
    b"}\n"
    b"   \n"
)


@pytest.mark.parametrize("source", [_MINIFIED, _NESTED, b"", b"\n\n", b"a\rb\r\nc"])
def test_line_table_byte_range_matches_reference(source: bytes) -> None:
    """Every (start, end) line pair, in range and out, maps to the same bytes."""
    table = _LineTable(source)
    count = len(source.splitlines())
    for start in range(-1, count + 3):
        for end in range(-1, count + 3):
            expected = _reference_byte_range(source, start, end)
            assert _content_byte_range(source, start, end, table) == expected
            assert _content_byte_range(source, start, end) == expected


def _symbols(path: str, language: str, spans: list[tuple[int, int]]) -> list[Any]:
    return [
        SimpleNamespace(
            path=path, language=language, fingerprint=None,
            span=Span(start, end, 0, 0),
        )
        for start, end in spans
    ]


def _all_line_pairs(source: bytes) -> list[tuple[int, int]]:
    count = len(source.splitlines())
    return [(s, e) for s in range(1, count + 2) for e in range(s, count + 2)]


def test_stamp_matches_reference_on_interleaved_files(tmp_path: Path) -> None:
    """Symbols of two files, interleaved, every line pair: each value equals
    the one-shot reference, and the same pair always gets the same value."""
    (tmp_path / "min.js").write_bytes(_MINIFIED)
    (tmp_path / "nested.js").write_bytes(_NESTED)
    a = _symbols("min.js", "javascript", [(1, 1)] * 5 + _all_line_pairs(_MINIFIED))
    b = _symbols("nested.js", "javascript", _all_line_pairs(_NESTED) * 2)
    interleaved = [s for pair in zip(a, b, strict=False) for s in pair] + a[len(b):] + b[len(a):]
    stamp_symbol_fingerprints(interleaved, tmp_path)
    for source, syms in ((_MINIFIED, a), (_NESTED, b)):
        for sym in syms:
            assert sym.fingerprint == _reference_fingerprint(
                "javascript", sym.span.start_line, sym.span.end_line, source,
            )
    # Reach: the fixtures produce real fingerprints, and distinct ones.
    assert a[0].fingerprint is not None
    assert len({s.fingerprint for s in b if s.fingerprint}) > 5


def test_a_shared_line_range_is_located_and_hashed_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fifty symbols on the one line of a minified file cost one subtree walk."""
    (tmp_path / "min.js").write_bytes(_MINIFIED)
    calls: list[tuple[int, int]] = []
    real = fp_mod._tree_sitter_context_fingerprint

    def counting(tree: Any, source: bytes, start: int, end: int) -> str | None:
        calls.append((start, end))
        return real(tree, source, start, end)

    monkeypatch.setattr(fp_mod, "_tree_sitter_context_fingerprint", counting)
    syms = _symbols("min.js", "javascript", [(1, 1)] * 50)
    stamp_symbol_fingerprints(syms, tmp_path)
    assert len(calls) == 1
    assert len({s.fingerprint for s in syms}) == 1
    assert syms[0].fingerprint == compute_symbol_fingerprint(
        "javascript", Span(1, 1, 0, 0), _MINIFIED,
    )
    # Control: one-shot calls do not share, so the probe does count repeats.
    calls.clear()
    for _ in range(3):
        compute_symbol_fingerprint("javascript", Span(1, 1, 0, 0), _MINIFIED)
    assert len(calls) == 3


def test_a_file_is_split_into_lines_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Many symbols of one file build one line table."""
    (tmp_path / "nested.js").write_bytes(_NESTED)
    built: list[int] = []
    real_init = _LineTable.__init__

    def counting_init(self: _LineTable, source: bytes) -> None:
        built.append(len(source))
        real_init(self, source)

    monkeypatch.setattr(_LineTable, "__init__", counting_init)
    stamp_symbol_fingerprints(
        _symbols("nested.js", "javascript", _all_line_pairs(_NESTED)), tmp_path,
    )
    assert built == [len(_NESTED)]
    # Control: the one-shot byte-range form builds a table per call.
    _content_byte_range(_NESTED, 2, 3)
    _content_byte_range(_NESTED, 2, 3)
    assert len(built) == 3


def test_a_files_tree_is_freed_before_the_next_file_is_parsed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Peak memory holds one parse tree, not every file's: when the second
    file is parsed, the first file's tree is already garbage."""
    for name in ("a.js", "b.js", "c.js"):
        (tmp_path / name).write_bytes(_NESTED)

    class _Tree:
        def __init__(self, inner: Any) -> None:
            self.root_node = inner.root_node

    alive_at_parse: list[list[bool]] = []
    refs: list[weakref.ref[_Tree]] = []
    real_parse = fp_mod._parse_tree_sitter

    def tracking_parse(grammar: str, source: bytes) -> Any:
        gc.collect()
        alive_at_parse.append([r() is not None for r in refs])
        tree = _Tree(real_parse(grammar, source))
        refs.append(weakref.ref(tree))
        return tree

    monkeypatch.setattr(fp_mod, "_parse_tree_sitter", tracking_parse)
    syms = []
    for name in ("a.js", "b.js", "c.js", "a.js", "b.js"):
        syms += _symbols(name, "javascript", [(2, 8), (4, 6)])
    stamp_symbol_fingerprints(syms, tmp_path)
    # Reach: each file parsed exactly once, though its symbols are interleaved.
    assert len(refs) == 3
    assert alive_at_parse == [[], [False], [False, False]]
    assert all(s.fingerprint is not None for s in syms)


def test_a_deep_python_expression_is_fingerprinted_without_recursing() -> None:
    """``x + x + ...`` thousands of terms long nests that many ``BinOp``
    nodes; the token walk keeps its own stack, so it walks the whole tree,
    and its tokens are the pre-order ones a short expression gives. The tree
    is built directly: how deep ``ast.parse`` itself goes depends on the
    Python version (3.11 stops sooner than 3.12)."""
    import ast
    import sys

    depth = sys.getrecursionlimit() * 3
    tree: ast.expr = ast.Name(id="x", ctx=ast.Load())
    for _ in range(depth):
        tree = ast.BinOp(left=tree, op=ast.Add(), right=ast.Name(id="x", ctx=ast.Load()))
    deep: list[str] = []
    fp_mod._walk_python_ast(tree, deep)
    assert deep.count("BinOp") == depth
    parts: list[str] = []
    fp_mod._walk_python_ast(ast.parse("a.b(1)"), parts)
    assert parts == [
        "Module", "Expr", "Call", "Attribute", "attr:b", "Name", "id:a", "Load",
        "Load", "Constant", "const:int:1",
    ]


def test_one_file_whose_fingerprint_raises_leaves_the_others_stamped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """An exception while one file is fingerprinted leaves that file's
    symbols without a fingerprint, says so on stderr, and the pass goes on."""
    for name in ("bad", "ok"):
        (tmp_path / f"{name}.py").write_text("def f():\n    return 1\n")
    real = fp_mod._compute_fingerprint

    def raising(language: str, span: Span, source: bytes, cache: Any, path: Path) -> Any:
        if path.stem == "bad":
            raise RecursionError("maximum recursion depth exceeded")
        return real(language, span, source, cache, path)

    monkeypatch.setattr(fp_mod, "_compute_fingerprint", raising)
    bad, ok = _symbols("bad.py", "python", [(1, 2)]), _symbols("ok.py", "python", [(1, 2)])
    stamp_symbol_fingerprints([*bad, *ok], tmp_path)
    assert bad[0].fingerprint is None
    assert ok[0].fingerprint is not None
    assert "[fingerprints] skipped" in capsys.readouterr().err

    def out_of_memory(*_args: Any) -> Any:
        raise MemoryError

    monkeypatch.setattr(fp_mod, "_compute_fingerprint", out_of_memory)
    with pytest.raises(MemoryError):
        stamp_symbol_fingerprints(_symbols("ok.py", "python", [(1, 2)]), tmp_path)
