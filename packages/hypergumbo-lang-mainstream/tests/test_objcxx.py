# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/objcxx.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/header_owner.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/objc.py
"""Objective-C++ files go through both the C++ and the ObjC analyzer.

A ``.mm`` (and an ObjC header that also holds C++) went to the ObjC analyzer
alone, whose grammar reads C++ as broken C: Gecko's ``void
nsCocoaWindow::Show(bool)`` was an ObjC *function* ``Show`` of no class, and
no C++ call in a ``.mm`` was an edge. Now the C++ analyzer parses the file's
C++ view (``objcxx.cpp_view``: the ObjC respelled away, byte for byte) and
owns every function outside an ObjC container; ObjC keeps the containers and
the message sends, and a send in a C++ function is drawn from its C++ symbol.

The fixtures copy the shapes of Gecko's ``widget/cocoa`` (written here, short).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_lang_mainstream.cpp import analyze_cpp, find_cpp_files
from hypergumbo_lang_mainstream.header_owner import is_objcxx_header, objcxx_headers
from hypergumbo_lang_mainstream.include_closure import include_directives
from hypergumbo_lang_mainstream.objc import analyze_objc, find_objc_files
from hypergumbo_lang_mainstream.objcxx import cpp_view, objcxx_scan

_HEADER = """\
#import <Cocoa/Cocoa.h>

@class NSView;
class nsFoo;

@interface FooView : NSView {
  nsFoo* mGeckoChild;
}
- (void)doThing;
@end

namespace mozilla {
class Helper {
 public:
  static int Compute(int a);
};
}  // namespace mozilla

class nsFoo final {
 public:
  void Show(bool aState);
  void Hide();
  NSView* mView;
};
"""

_SOURCE = """\
#import "nsFoo.h"

int mozilla::Helper::Compute(int a) { return a; }

void nsFoo::Hide() {}

void nsFoo::Show(bool aState) {
  NS_OBJC_BEGIN_TRY_IGNORE_BLOCK;
  [mView setHidden:!aState];
  BOOL visible = [mView isHidden];
  Hide();
  NS_OBJC_END_TRY_IGNORE_BLOCK;
}

static void FreeHelper() { [NSApp terminate:nil]; }

@implementation FooView
- (void)doThing {
  [self display];
}
@end
"""


def _view(text: str) -> str:
    out = cpp_view(text.encode()).decode()
    assert len(out) == len(text)
    assert [i for i, c in enumerate(out) if c == "\n"] == [i for i, c in enumerate(text) if c == "\n"]
    return out


# ---------------------------------------------------------------- the C++ view

@pytest.mark.parametrize(("text", "expected"), [
    pytest.param("x = [w isVisible];", "x = (w          );", id="unary send is a value"),
    pytest.param("[w setTitle:Name(t) tag:2];", "(w ,        Name(t) ,   2);",
                 id="keyword send keeps its C++ arguments"),
    pytest.param("[[w window] close];", "((w       )      );", id="nested send"),
    pytest.param('s = @"x";', 's =  "x";', id="string literal loses @"),
    pytest.param("a = @[x, y];", "a = 0      ;", id="array literal"),
    pytest.param("b = @YES;", "b =  YES;", id="boxed literal loses @"),
    pytest.param("f(@selector(foo:));", "f(0              );", id="selector"),
    pytest.param("if (@available(macOS 11, *)) {}", "if (1                      ) {}", id="available"),
    pytest.param("run(^{ go(); });", "run(0         );", id="block literal"),
    pytest.param("void (^cb)(int);", "void (*cb)(int);", id="block pointer"),
    pytest.param("@try { f(); } @catch (NSException* e) { g(); }",
                 "     { f(); }                         { g(); }", id="try catch"),
    pytest.param("for (NSView* v in views) { [v display]; }",
                 "for (NSView* v  : views) { (v        ); }", id="fast enumeration"),
    pytest.param("for (id v in [w subviews]) {}", "for (id v  : (w         )) {}",
                 id="fast enumeration over a send"),
    pytest.param("CFTypeRef r = (__bridge CFTypeRef)@\"s\";", "CFTypeRef r = (         CFTypeRef) \"s\";",
                 id="bridge cast"),
])
def test_cpp_view_respells_objc(text: str, expected: str) -> None:
    assert _view(text) == expected


def test_a_container_is_blanked_but_its_directives_kept() -> None:
    text = "@interface A : NSObject\n#ifdef X\n- (void)f;\n#endif\n@end\nint g();\n"
    out = _view(text)
    assert "#ifdef X" in out and "#endif" in out and "int g();" in out
    assert "interface" not in out and "(void)f" not in out
    regions = objcxx_scan(text.encode())
    assert regions.containers == [(0, text.index("@end") + 4)]


@pytest.mark.parametrize("text", [
    pytest.param("auto f = [this, &x](int a) { return v[a]; };", id="lambda and subscript"),
    pytest.param("[[nodiscard]] int f(); auto [a, b] = p;", id="attribute, structured binding"),
    pytest.param("// mail me@example.org [a b]\nint x = y[i];", id="ObjC-looking text in a comment"),
    pytest.param('const char* s = "@interface [a b]"; int z = q ^ {1}.x;', id="in a string"),
    pytest.param("_Nonnull int* p;", id="clang qualifier alone"),
])
def test_cpp_without_objc_is_unchanged(text: str) -> None:
    assert cpp_view(text.encode()) == text.encode()


def test_import_is_an_include_for_the_include_closure() -> None:
    assert include_directives(b'#import "a.h"\n#include <b.h>\n') == [("a.h", True), ("b.h", False)]


# -------------------------------------------------------------- which files

def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (root / rel).write_text(text)


def test_objcxx_files_go_to_both_analyzers(tmp_path: Path) -> None:
    _write(tmp_path, {
        "nsFoo.h": _HEADER, "nsFoo.mm": _SOURCE,
        "Pure.h": "#import <Foundation/Foundation.h>\n@interface P : NSObject\n@end\n",
        "util.cpp": "int u() { return 0; }\n",
    })
    cpp_files = {p.name for p in find_cpp_files(tmp_path)}
    objc_files = {p.name for p in find_objc_files(tmp_path)}
    assert {"nsFoo.h", "nsFoo.mm"} <= cpp_files & objc_files
    assert "Pure.h" in objc_files and "Pure.h" not in cpp_files  # control: no C++ in it
    assert [p.name for p in objcxx_headers(tmp_path)] == ["nsFoo.h"]
    assert is_objcxx_header(tmp_path / "missing.h") is False


# ------------------------------------------------------- owners and anchors

@pytest.fixture()
def mixed(tmp_path: Path):
    _write(tmp_path, {"nsFoo.h": _HEADER, "nsFoo.mm": _SOURCE})
    return analyze_cpp(tmp_path), analyze_objc(tmp_path)


def test_cpp_owns_the_cpp_of_an_objcxx_file(mixed) -> None:
    cpp, _objc = mixed
    named = {(s.kind, s.name, Path(s.path).name) for s in cpp.symbols}
    assert ("method", "nsFoo::Show", "nsFoo.mm") in named
    assert ("method", "mozilla::Helper::Compute", "nsFoo.mm") in named
    assert ("function", "FreeHelper", "nsFoo.mm") in named
    assert ("class", "nsFoo", "nsFoo.h") in named
    # no junk from the ObjC the view blanked
    assert not any(s.name in ("FooView", "doThing", "NSView") for s in cpp.symbols)


def test_no_construct_is_emitted_by_both(mixed) -> None:
    cpp, objc = mixed
    objc_callables = {(Path(s.path).name, s.span.start_line) for s in objc.symbols
                      if s.kind in ("function", "method", "class")}
    cpp_callables = {(Path(s.path).name, s.span.start_line) for s in cpp.symbols
                     if s.kind in ("function", "method", "class")}
    assert objc_callables  # reach: ObjC still emits its own
    assert objc_callables.isdisjoint(cpp_callables)
    assert not any(s.kind == "function" for s in objc.symbols if s.path.endswith(".mm"))


def test_a_send_in_a_cpp_method_is_drawn_from_it(mixed) -> None:
    cpp, objc = mixed
    show = next(s for s in cpp.symbols if s.name == "nsFoo::Show")
    free = next(s for s in cpp.symbols if s.name == "FreeHelper")
    do_thing = next(s for s in objc.symbols if s.name == "FooView.doThing" and s.path.endswith(".mm"))
    sends = {e.line: e.src for e in objc.edges if e.edge_type == "calls"}
    assert sends[9] == show.id and sends[10] == show.id
    assert sends[15] == free.id
    assert sends[19] == do_thing.id  # control: a send in an ObjC method stays ObjC's


def test_a_cpp_call_in_an_objcxx_file_resolves(mixed) -> None:
    cpp, _objc = mixed
    show = next(s for s in cpp.symbols if s.name == "nsFoo::Show")
    hide = next(s for s in cpp.symbols if s.name == "nsFoo::Hide")
    assert any(e.src == show.id and e.dst == hide.id for e in cpp.edges if e.edge_type == "calls")
