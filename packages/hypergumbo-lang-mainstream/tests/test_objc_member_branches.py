# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/objc.py
"""Members of an Objective-C body under ``#ifdef`` / ``#ifndef`` are symbols
(WI-rivin part 2).

tree-sitter-objc reads the members of an ``@implementation``, ``@interface``
or ``@protocol`` under ``#if`` as Objective-C, but under ``#ifdef`` or
``#ifndef`` as C: ``- (int)run { .. }`` became an ``expression_statement``
(``-(int)run`` with a MISSING ``;``) and a ``compound_statement``, with no
ERROR node, and no method was emitted. The file is now parsed a second time
with each such ``#ifdef`` / ``#ifndef`` keyword spelled ``#if`` (padded to
its width: the same bytes, so every span and every name is read from the file
as written), and that parse is kept when it has strictly less damage. The
branches a member hashes are still read off the directives as written
(``#ifdef FAST``, ``#ifdef FAST #else``), so a member's id is the one it gets
when the same branch wraps its whole class.
"""
from __future__ import annotations

from pathlib import Path

import tree_sitter
import tree_sitter_objc

from hypergumbo_lang_mainstream.objc import (
    _objc_member_branch_respelling,
    _objc_parse_source,
    analyze_objc,
)

_MEMBER_BRANCHES = """\
@implementation Foo
- (int)go { return 0; }
#ifdef FAST
- (int)run { [self go]; return 1; }
#else
- (int)run { return 2; }
#endif
@end
"""

_CLASS_BRANCHES = """\
#ifdef FAST
@implementation Foo
- (int)run { [self go]; return 1; }
@end
#else
@implementation Foo
- (int)run { return 2; }
@end
#endif
"""


def _symbols(root: Path, rel: str, text: str) -> list:
    root.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(text)
    return analyze_objc(root).symbols


def test_methods_under_ifdef_and_else_in_one_implementation_are_symbols(tmp_path: Path) -> None:
    syms = _symbols(tmp_path / "m", "a.m", _MEMBER_BRANCHES)
    runs = sorted((s for s in syms if s.name == "Foo.run"), key=lambda s: s.span.start_line)
    assert [(s.kind, s.span.start_line) for s in runs] == [("method", 4), ("method", 6)]
    assert len({s.stable_id for s in runs}) == 2
    # The branch is hashed as written: the ids a method gets when the same
    # branches wrap its whole @implementation.
    wrapped = sorted(
        (s for s in _symbols(tmp_path / "c", "a.m", _CLASS_BRANCHES) if s.name == "Foo.run"),
        key=lambda s: s.span.start_line,
    )
    assert [s.stable_id for s in runs] == [s.stable_id for s in wrapped]
    go = next(s for s in syms if s.name == "Foo.go")
    assert go.span.start_line == 2  # the unguarded member is read as before


def test_a_send_in_a_guarded_method_is_drawn_from_it(tmp_path: Path) -> None:
    (tmp_path / "a.m").write_text(_MEMBER_BRANCHES)
    result = analyze_objc(tmp_path)
    run = next(s for s in result.symbols if s.name == "Foo.run" and s.span.start_line == 4)
    go = next(s for s in result.symbols if s.name == "Foo.go")
    sends = [e for e in result.edges if e.edge_type == "calls" and e.line == 4]
    assert [(e.src, e.dst) for e in sends] == [(run.id, go.id)]


def test_interface_members_under_ifndef_are_symbols(tmp_path: Path) -> None:
    members = "- (int)run;\n@property int p;\n"
    inner = _symbols(tmp_path / "i", "a.h",
                     f"@interface Foo : NSObject\n#ifndef SLOW\n{members}#endif\n- (int)go;\n@end\n")
    outer = _symbols(tmp_path / "o", "a.h",
                     f"#ifndef SLOW\n@interface Foo : NSObject\n{members}@end\n#endif\n"
                     "@interface Bar\n@end\n")
    got = {(s.kind, s.name): s.stable_id for s in inner if s.kind in ("method", "property")}
    assert set(got) == {("method", "Foo.run"), ("property", "Foo.p"), ("method", "Foo.go")}
    want = {(s.kind, s.name): s.stable_id for s in outer if s.kind in ("method", "property")}
    assert got[("method", "Foo.run")] == want[("method", "Foo.run")]
    assert got[("property", "Foo.p")] == want[("property", "Foo.p")]


def test_a_file_the_grammar_reads_is_parsed_once_as_written() -> None:
    """Control: members under ``#if`` parse as Objective-C already, and a
    misparsed file keeps its own bytes (only the parse is of a respelling)."""
    parser = tree_sitter.Parser(tree_sitter.Language(tree_sitter_objc.language()))
    clean = _MEMBER_BRANCHES.replace("#ifdef FAST", "#if FAST   ").encode()
    source, tree = _objc_parse_source(parser, clean)
    assert source == clean and str(tree.root_node) == str(parser.parse(clean).root_node)
    raw = _MEMBER_BRANCHES.encode()
    source, tree = _objc_parse_source(parser, raw)
    assert source == raw
    assert not tree.root_node.has_error
    assert str(parser.parse(raw).root_node) != str(tree.root_node)


def test_a_nested_ifdef_in_a_body_is_read_too(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, "a.m", (
        "@implementation Foo\n#ifdef A\n#ifdef B\n- (int)run { return 1; }\n#endif\n#endif\n"
        "- (int)go { return 0; }\n@end\n"
    ))
    assert sorted(s.name for s in syms if s.kind == "method") == ["Foo.go", "Foo.run"]


def test_only_a_body_s_conditional_is_respelled() -> None:
    """Control: an ``#ifdef`` at file scope holds C either way and keeps its
    keyword; the one in the ``@implementation`` is respelled to its width."""
    parser = tree_sitter.Parser(tree_sitter.Language(tree_sitter_objc.language()))
    raw = ("#ifdef X\nint f(void) { return 0; }\n#endif\n" + _MEMBER_BRANCHES).encode()
    out = _objc_member_branch_respelling(parser.parse(raw), raw)
    assert len(out) == len(raw)
    assert out.startswith(b"#ifdef X\n")
    assert out.count(b"#ifdef") == 1 and b"#if    FAST" in out


def test_a_respelling_that_repairs_nothing_is_not_kept() -> None:
    """Control: the file's damage is elsewhere (``int )(;``); its body's
    ``#ifdef`` parses as well either way, so the parse as written is kept."""
    parser = tree_sitter.Parser(tree_sitter.Language(tree_sitter_objc.language()))
    raw = b"@implementation Foo\n#ifdef A\nstatic int k = 1;\n#endif\n@end\nint )(;\n"
    source, tree = _objc_parse_source(parser, raw)
    assert source == raw and tree.root_node.has_error  # reach: damaged
    assert str(tree.root_node) == str(parser.parse(raw).root_node)
