# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/objcxx.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/objc.py
"""Objective-C++: functions written inside an ObjC container, forward
protocols, and the C++ calls an ObjC method makes.

- An out-of-line C++ method or a C function written between two ObjC
  methods of an ``@implementation`` is C++'s, as it is outside one: the C++
  view keeps it, and its sends are drawn from it.
- ``@protocol P;`` is a statement, like ``@class``, not a container to the
  next ``@end``.
- A qualified call broken over a line is qualified.
- A bare call in an ObjC method does not mean a function of a named
  namespace unless a using-directive opens it.
- A send nested hundreds deep does not exhaust the recursion limit.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from types import SimpleNamespace

from hypergumbo_core.analyze.base import iter_tree
from hypergumbo_core.ir import Span, Symbol
from hypergumbo_lang_mainstream import objc
from hypergumbo_lang_mainstream.cpp import analyze_cpp
from hypergumbo_lang_mainstream.objc import _ObjCxxCallers, _objcxx_in_container, analyze_objc
from hypergumbo_lang_mainstream.objcxx import cpp_view, objcxx_scan

_PANE = """\
#import <Cocoa/Cocoa.h>
class Pane {
 public:
  void Paint(int depth);
  void Flush();
};
@interface PaneView : NSView {
  Pane* mPane;
}
- (void)drawRect:(NSRect)r;
@end
@implementation PaneView
- (void)drawRect:(NSRect)r {
  mPane->Flush();
}
void Pane::Paint(int depth) {
  Flush();
  [[NSColor redColor] set];
}
static void Tint(id view) {
  [view setNeedsDisplay:YES];
}
- (void)tint {
  Tint(self);
}
@end
void Pane::Flush() {}
"""


def _graph(tmp_path: Path, files: dict[str, str]):
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    cpp, objc = analyze_cpp(tmp_path), analyze_objc(tmp_path)
    symbols = {s.id: s for s in [*cpp.symbols, *objc.symbols]}
    named = {(s.language, s.kind, s.name) for s in symbols.values()}

    def name(node_id: str) -> str:
        return symbols[node_id].name if node_id in symbols else node_id.split(":")[-2]

    calls = {
        (name(e.src), name(e.dst), e.is_resolved)
        for e in [*cpp.edges, *objc.edges] if e.edge_type == "calls"
    }
    return named, calls


def test_a_function_in_an_implementation_is_cpps(tmp_path: Path) -> None:
    named, calls = _graph(tmp_path, {"Pane.mm": _PANE})
    assert ("cpp", "method", "Pane::Paint") in named
    assert ("cpp", "function", "Tint") in named
    assert not any(lang == "objc" and kind == "function" for lang, kind, _ in named)
    assert ("Pane::Paint", "Pane::Flush", True) in calls
    assert ("Pane::Paint", "set", False) in calls  # its send is drawn from it
    assert ("Tint", "setNeedsDisplay.", False) in calls
    assert ("PaneView.tint", "Tint", True) in calls  # and it has its caller
    # Control: the ObjC methods around them stay ObjC's.
    assert ("objc", "method", "PaneView.tint") in named
    assert ("PaneView.drawRect:", "Pane::Flush", True) in calls


def test_the_container_is_blanked_around_its_functions() -> None:
    regions = objcxx_scan(_PANE.encode())
    view = regions.cpp_view.decode()
    assert "void Pane::Paint(int depth) {" in view
    assert "static void Tint(id view) {" in view
    assert "drawRect" not in view and "@implementation" not in view
    start = _PANE.index("void Pane::Paint")
    assert not _objcxx_in_container(start, regions.containers)
    assert _objcxx_in_container(_PANE.index("- (void)tint"), regions.containers)
    assert cpp_view(regions.cpp_view) == regions.cpp_view  # its own view is stable


def test_what_a_container_head_holds_is_no_function() -> None:
    """A category ``( .. )``, a superclass, protocols and an ivar block are
    the head; a property, a method and a braced initializer are no function."""
    text = (
        "@interface PaneView () <Painting> {\n  int mDepth;\n}\n@end\n"
        "@implementation PaneView (Extra) : NSView\n"
        "@synthesize depth;\n"
        "static int kSizes[] = { 1 };\n"
        "static auto kTint = [](int x) { return x; };\n"
        "- (void)a:(int)x { }\n"
        "@optional\n"
        "Pane operator-(Pane a) { return a; }\n"
        "@end\n"
    )
    view = cpp_view(text.encode()).decode()
    assert "Pane operator-(Pane a) { return a; }" in view
    for gone in ("mDepth", "kSizes", "kTint", "- (void)a", "synthesize"):
        assert gone not in view


def test_a_forward_protocol_is_a_statement() -> None:
    text = (
        "@protocol Painting;\n@protocol Inking, Shading;\nclass Inker { void Ink(); };\n"
        "@interface V : NSView\n@end\n"
    )
    view = cpp_view(text.encode()).decode()
    assert "class Inker { void Ink(); };" in view
    assert "Painting" not in view and "Shading" not in view
    # Control: a protocol with a body is a container.
    body = "@protocol Painting\n- (void)paint;\n@end\nvoid Draw() {}\n"
    assert "paint" not in cpp_view(body.encode()).decode()


_UTIL = """\
#import <Cocoa/Cocoa.h>
namespace ui { void Draw(int x) {} }
namespace { void Local(int x) {} }
void Global(int x) {}
"""


def _sender(body: str, prefix: str = "") -> str:
    return (
        _UTIL + prefix
        + "@interface V : NSView\n- (void)go;\n@end\n"
        + "@implementation V\n- (void)go {\n" + body + "\n}\n@end\n"
    )


def test_a_qualified_call_over_a_line_break_is_qualified(tmp_path: Path) -> None:
    _, calls = _graph(tmp_path, {"v.mm": _sender("  ui::\n    Draw(1);")})
    assert ("V.go", "Draw", True) in calls


def test_a_qualified_call_broken_after_its_qualifier_binds_no_bare_function(
    tmp_path: Path,
) -> None:
    """``other::`` then ``Global(1)`` on the next line names ``other::Global``,
    which the file does not define: not the global ``Global``."""
    _, calls = _graph(tmp_path, {"v.mm": _sender("  other::\n    Global(1);")})
    assert not any(src == "V.go" and dst == "Global" for src, dst, _ in calls)


def test_a_bare_call_means_no_function_of_a_named_namespace(tmp_path: Path) -> None:
    _, calls = _graph(tmp_path, {"v.mm": _sender("  Draw(1);\n  Local(2);\n  Global(3);")})
    assert not any(src == "V.go" and dst == "Draw" for src, dst, _ in calls)
    assert ("V.go", "Local", True) in calls
    assert ("V.go", "Global", True) in calls


def test_a_using_directive_opens_the_namespace(tmp_path: Path) -> None:
    _, calls = _graph(
        tmp_path, {"v.mm": _sender("  Draw(1);", prefix="using namespace ui;\n")},
    )
    assert ("V.go", "Draw", True) in calls


def test_a_send_nested_deep_is_read(tmp_path: Path, monkeypatch) -> None:
    """The nested receivers are walked in a loop: at a recursion limit of 600
    frames, 500 nested sends are read (one frame per level exhausted it)."""
    depth = 500
    (tmp_path / "d.mm").write_text(
        "#import <Foundation/Foundation.h>\nvoid Deep() {\n  id x = "
        + "[" * depth + "a b" + "] b" * (depth - 1) + "];\n}\n"
    )
    limit = sys.getrecursionlimit()
    sys.setrecursionlimit(600)
    try:
        result = analyze_objc(tmp_path)
    finally:
        sys.setrecursionlimit(limit)
    assert sum(e.edge_type == "calls" for e in result.edges) == depth


@pytest.mark.parametrize("phase", ["_extract_symbols_from_file", "_extract_edges_from_file"])
def test_a_file_that_exhausts_the_recursion_limit_is_failed_alone(
    tmp_path: Path, monkeypatch, phase: str,
) -> None:
    (tmp_path / "a.mm").write_text("#import <Foundation/Foundation.h>\nvoid A() { [x a]; }\n")
    (tmp_path / "b.mm").write_text("#import <Foundation/Foundation.h>\nvoid B() { [x b]; }\n")
    real = getattr(objc, phase)

    def failing(path, *args, **kwargs):
        if path.name == "b.mm":
            raise RecursionError("maximum recursion depth exceeded")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(objc, phase, failing)
    result = analyze_objc(tmp_path)
    assert any(e.edge_type == "calls" and "a.mm:" in e.src for e in result.edges)
    assert not any("b.mm:" in e.src for e in result.edges)
    assert [f["path"] for f in result.run.failed_files] == ["b.mm"]
    assert result.run.failed_files[0]["reason"].startswith("analysis_error: ")
    assert ": RecursionError: " in result.run.failed_files[0]["reason"]


def _fn(name: str, start: tuple[int, int], end: tuple[int, int]) -> Symbol:
    return Symbol(
        id=f"cpp:a.mm:{start[0]}-{end[0]}:{name}:function", name=name, kind="function",
        language="cpp", path="a.mm",
        span=Span(start_line=start[0], end_line=end[0], start_col=start[1], end_col=end[1]),
    )


def test_the_caller_is_the_innermost_function_holding_the_send() -> None:
    outer = _fn("Outer", (1, 0), (20, 1))
    inner = _fn("Inner", (5, 2), (8, 3))
    later = _fn("Later", (22, 0), (30, 1))
    callers = _ObjCxxCallers([], [later, inner, outer])

    def at(line: int, col: int):
        return callers.caller_at(SimpleNamespace(start_point=(line - 1, col)))

    assert at(6, 4) is inner
    assert at(10, 0) is outer  # after Inner ended, still in Outer
    assert at(25, 0) is later
    assert at(21, 0) is None
    assert at(31, 0) is None


def test_a_send_on_an_unnamed_receiver_returns_no_class() -> None:
    """``[Make() copy]``: the receiver is neither a name nor a send, so the
    walk has no class to start from. Control: ``[[Pane alloc] init]``."""
    import tree_sitter
    import tree_sitter_objc

    parser = tree_sitter.Parser(tree_sitter.Language(tree_sitter_objc.language()))

    def result(expr: str):
        source = f"void f() {{ id y = {expr}; }}\n".encode()
        tree = parser.parse(source)
        sends = [n for n in iter_tree(tree.root_node) if n.type == "message_expression"]
        return objc._objc_send_result_class(sends[0], source, {}, {})

    assert result("[Make() copy]") is None
    assert result("[[Pane alloc] init]") == "Pane"


def test_a_literal_receiver_is_a_send() -> None:
    """``[@{..} objectForKey:k]`` and ``[^{..} copy]``: the ``}`` closing the
    literal ends the receiver, so the bracket is a send, respelled; and the
    view of the view is the view. A send after a block statement is still
    one (``{ } [a b]``)."""
    text = (
        'id v = [@{@"k": Make()} objectForKey:@"k"];\n'
        "id w = [^{ Run(); } copy];\n"
        "void f() { { } [a b]; }\n"
    )
    view = cpp_view(text.encode())
    lines = view.decode().splitlines()
    assert lines[0].startswith("id v = (0") and "objectForKey" not in lines[0]
    assert lines[1].startswith("id w = (0") and "copy" not in lines[1]
    assert lines[2] == "void f() { { } (a  ); }"
    assert cpp_view(view) == view


def test_a_file_whose_cpp_reading_fails_is_failed_alone(tmp_path: Path, monkeypatch) -> None:
    """The C++ reading of each Objective-C++ file runs before pass 1; one
    file's exception there records that file as failed and skips it, and the
    run goes on with the others."""
    (tmp_path / "a.mm").write_text("#import <Foundation/Foundation.h>\nvoid A() { [x a]; }\n")
    (tmp_path / "b.mm").write_text("#import <Foundation/Foundation.h>\nvoid B() { [x b]; }\n")
    real = objc._objcxx_cpp_callers

    def failing(path, *args, **kwargs):
        if path.name == "b.mm":
            raise ValueError("bad bytes")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(objc, "_objcxx_cpp_callers", failing)
    result = analyze_objc(tmp_path)
    assert any(e.edge_type == "calls" and "a.mm:" in e.src for e in result.edges)
    assert not any("b.mm" in s.path for s in result.symbols)
    (failed,) = result.run.failed_files
    assert failed["path"] == "b.mm"
    assert failed["reason"].startswith("analysis_error: objective-c++ scan: ValueError: bad bytes")
    assert (result.run.files_analyzed, result.run.files_skipped) == (1, 1)
