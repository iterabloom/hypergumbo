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
from hypergumbo_lang_mainstream.header_owner import cpp_headers, is_objcxx_header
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
  mGeckoChild->Show(true);
  self->mGeckoChild->Hide();
  mozilla::Helper::Compute(2);
  FreeHelper();
  mGeckoChild->Missing();
  Unknown();
  other->mGeckoChild->Hide();
  (mGeckoChild)->Hide();
  untyped->Hide();
  (*fp)(1);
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
    pytest.param('run(^{ go(); }); s = @"x";', 'run(0         ); s =  "x";', id="block literal"),
    pytest.param("void (^cb)(int); b = @YES;", "void (*cb)(int); b =  YES;", id="block pointer"),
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
    pytest.param("f(q, ^(int e) { g(e); }); void (^cb)(int);", id="clang blocks alone"),
    pytest.param("// see @interface\nf(q, ^(int e) { g(e); });", id="blocks and ObjC text in a comment"),
    # A C++ loop variable named ``in``, in a file a comment's ``@`` opens to
    # the scan: no fast enumeration.
    pytest.param("// @brief sum\nfor (auto in : ins) {}", id="range-for over a variable named in"),
    pytest.param("// @brief\nfor (std::string in : lines) {}", id="qualified type, variable in"),
    pytest.param("// @brief\nfor (int in = 0; in < n; ++in) {}", id="counting for, variable in"),
    pytest.param("// @brief\nfor (int in, j; in < j;) {}", id="declarators, variable in"),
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
    assert [p.name for p in cpp_headers(tmp_path, owned=False)] == ["nsFoo.h"]
    assert is_objcxx_header(tmp_path / "missing.h") is False


@pytest.mark.parametrize(("text", "objcxx"), [
    pytest.param("/// may trigger `CA::copy_image`\nstatic inline int f(int a) { return a; }\n",
                 False, id="a :: name in a line comment"),
    pytest.param("/* namespace a {\n class K { }; */\nint g(void);\n", False,
                 id="C++ in a block comment"),
    pytest.param('static const char* s = "a::b";\nchar c = \':\';\n', False,
                 id="a :: in a string"),
    pytest.param("// see std::max\nnamespace n { int h(); }\n", True,
                 id="C++ after the comment"),
    pytest.param('char q = \'"\'; int k = std::abs(-1);\n', True,
                 id="a quote in a character literal does not hide what follows"),
])
def test_cpp_in_comments_or_strings_does_not_make_a_header_objcxx(
    tmp_path: Path, text: str, objcxx: bool,
) -> None:
    """A pure ObjC header whose prose names a C++ entity (SDWebImage's
    ``SDImageCoderHelper.h``) stays ObjC's alone, its C function with it."""
    _write(tmp_path, {"H.h": "#import <Foundation/Foundation.h>\n" + text,
                      "a.m": "@implementation A\n@end\n"})
    assert is_objcxx_header(tmp_path / "H.h") is objcxx
    assert ("H.h" in {p.name for p in find_cpp_files(tmp_path)}) is objcxx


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


@pytest.mark.parametrize(("text", "expected"), [
    pytest.param('#define M(x) \\\n  [x go] /* c */\nx = @"a";', '#define M(x) \\\n  [x go] /* c */\nx =  "a";',
                 id="a continued directive is left alone"),
    pytest.param('s = R"d([a b])d"; c = \'[\'; n = 1.5e+3; x = @"a";',
                 's = R"d([a b])d"; c = \'[\'; n = 1.5e+3; x =  "a";', id="raw string, char, number"),
    pytest.param("v = a[i]; w = [b c]; x = @1; y = 2 [d e];", "v = a[i]; w = (b  ); x =  1; y = 2 [d e];",
                 id="a subscript and a bracket after an operand are no sends"),
    pytest.param("x = @{k : v}; y = @protocol(P); z = @(n);", "x = 0       ; y = 0           ; z =  (n);",
                 id="dictionary, protocol expression, boxed expression"),
    pytest.param("x = a ^ b; f(^BOOL(id o){ return YES; }); @throw e;",
                 "x = a ^ b; f(^BOOL(id o){ return YES; });  throw e;", id="xor and a typed block stay"),
    pytest.param("for (int i = 0; i < n; i++) {} @catch;", "for (int i = 0; i < n; i++) {}  catch;",
                 id="a classic for, a catch with no parentheses"),
    pytest.param("@interface A\n- (void)f;\n", "            \n          \n", id="a container with no @end"),
    pytest.param("@class A", "        ", id="a declaration with no semicolon"),
    pytest.param("for (x in [a b]", "for (x in (a  )", id="an unclosed for: its in stays"),
    pytest.param("x = /* [a b] */ [a b]; y = [a; z = [a, b]; for (auto& v : vs) {}",
                 "x = /* [a b] */ (a  ); y = [a; z = [a, b]; for (auto& v : vs) {}",
                 id="comment, unclosed bracket, a list, a range-for"),
    pytest.param("f(^(int v) { g(v); }, @YES);", "f(0                 ,  YES);", id="block with parameters"),
    pytest.param("x = a[i + j]; y = @1;", "x = a[i + j]; y =  1;", id="a subscript of an expression"),
])
def test_cpp_view_edge_cases(text: str, expected: str) -> None:
    assert _view(text) == expected


def test_a_cpp_call_in_an_objc_method_binds_its_declared_target(mixed) -> None:
    cpp, objc = mixed
    by_name = {s.name: s.id for s in cpp.symbols}
    do_thing = next(s for s in objc.symbols if s.name == "FooView.doThing" and s.path.endswith(".mm"))
    calls = {e.line: (e.dst, e.resolved_by) for e in objc.edges
             if e.edge_type == "calls" and e.src == do_thing.id and e.dst.startswith("cpp:")}
    assert calls == {
        20: (by_name["nsFoo::Show"], "receiver_type"),  # an ivar's declared class
        21: (by_name["nsFoo::Hide"], "receiver_type"),  # self->ivar
        22: (by_name["mozilla::Helper::Compute"], "qualified"),
        23: (by_name["FreeHelper"], "same_file"),
    }  # Missing(), Unknown(), another object's ivar, an untyped or parenthesized
    # receiver, a call through a pointer: no target given in hand, no edge


def test_an_overloaded_name_binds_nothing(tmp_path: Path) -> None:
    _write(tmp_path, {
        "a.h": "#import <Cocoa/Cocoa.h>\nclass K { public: void f(int); void f(); };\n"
               "@interface V : NSObject { K* mK; }\n@end\n",
        "a.mm": '#import "a.h"\nvoid K::f(int) {}\nvoid K::f() {}\n'
                "@implementation V\n- (void)go { mK->f(); }\n@end\n",
    })
    objc = analyze_objc(tmp_path)
    go = next(s for s in objc.symbols if s.name == "V.go")
    assert not any(e.src == go.id and e.dst.startswith("cpp:") for e in objc.edges)
    k_calls = [e for e in analyze_cpp(tmp_path).symbols if e.name == "K::f"]
    assert len(k_calls) >= 2  # reach: both overloads are there to choose from


def test_a_cpp_name_in_a_send_argument_is_no_selector_keyword(tmp_path: Path) -> None:
    _write(tmp_path, {"a.mm": (
        "void f(NSDictionary* d, int s) {\n"
        "  [d setObject:nsCocoaUtils::ToNSString(s) forKey:mozilla::widget::kKey];\n"
        "  [d setObject:s forKey:s];\n"
        "}\n"
    )})
    names = [(e.meta or {}).get("callee_name") for e in analyze_objc(tmp_path).edges if e.edge_type == "calls"]
    assert names == ["setObject:forKey:", "setObject:forKey:"]  # the second: control


def test_the_class_around_a_call_is_named_without_reading_every_member() -> None:
    """``_get_enclosing_class_objc`` names the ``@implementation`` around a
    node from its first identifier, without building the list of every
    method in it: once per C++ call and per send, that list made a class of
    n methods cost n per call (quadratic in the class)."""
    import time

    import tree_sitter
    import tree_sitter_objc

    from hypergumbo_lang_mainstream.objc import _get_enclosing_class_objc

    methods = 10000
    source = ("@implementation Big\n" + "".join(
        f"- (int)m{i} {{ return {i}; }}\n" for i in range(methods)) + "@end\n").encode()
    tree = tree_sitter.Parser(tree_sitter.Language(tree_sitter_objc.language())).parse(source)
    implementation = tree.root_node.children[0]
    bodies = [d.children[0] for d in implementation.children if d.type == "implementation_definition"]
    assert len(bodies) == methods
    began = time.process_time()
    names = {_get_enclosing_class_objc(body, source) for body in bodies}
    assert time.process_time() - began < 2.0
    assert names == {"Big"}


def test_a_send_is_drawn_from_the_cpp_symbol_the_run_emits(tmp_path: Path) -> None:
    """A tree that ``#define``s an XPCOM table macro itself turns the name off
    for the C++ analyzer (``cpp_xpcom.foreign_definitions``). The ObjC
    analyzer's C++ reading of an Objective-C++ file must use the run's set
    too: with none, it blanked ``NS_DECL_ISUPPORTS``, read ``Foo::Bar`` one
    line lower than the C++ analyzer did, and drew the send from an id no
    analyzer emits."""
    _write(tmp_path, {
        "compat.h": "#define NS_DECL_ISUPPORTS /* this tree's own meaning */\n",
        "util.cpp": "int u() { return 0; }\n",
        "a.mm": '#include "compat.h"\n#import <Foundation/Foundation.h>\n'
                "class Foo {\n public:\n  NS_DECL_ISUPPORTS\n  void Bar(id obj) { [obj ping]; }\n};\n",
    })
    cpp_ids = {s.id for s in analyze_cpp(tmp_path).symbols}
    objc = analyze_objc(tmp_path)
    sends = [e for e in objc.edges if e.edge_type == "calls" and e.dst.split(":")[-2] == "ping"]
    assert len(sends) == 1 and sends[0].src in cpp_ids


_SHARED_TREE = {
    "util.cpp": "int u() { return 0; }\n",
    "V.h": "#import <Foundation/Foundation.h>\nnamespace v { int twice(int); }\n@interface V : NSObject\n@end\n",
    "a.mm": '#import "V.h"\nnamespace v { int twice(int x) { return x * 2; } }\n'
            "@implementation V\n- (void)go { v::twice(1); [self ping]; }\n@end\n"
            "void Run(id obj) { [obj ping]; }\n",
}


def test_a_run_reads_an_objcxx_file_through_the_cpp_front_end_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Under the run's FileIndex, the ObjC analyzer takes the C++ functions of
    an Objective-C++ file from the C++ analyzer's pass instead of parsing the
    file again, and draws the same edges as when it reads them itself."""
    from hypergumbo_core.discovery import FileIndex, set_file_index
    from hypergumbo_lang_mainstream import cpp

    _write(tmp_path, _SHARED_TREE)
    alone = analyze_objc(tmp_path)
    parses: list[int] = []
    real = cpp.CppAnalyzer.parse_source

    def counted(self, parser, source, *args):  # type: ignore[no-untyped-def]
        parses.append(1)
        return real(self, parser, source, *args)

    monkeypatch.setattr(cpp.CppAnalyzer, "parse_source", counted)
    set_file_index(FileIndex.build(tmp_path))
    try:
        cpp_result = analyze_cpp(tmp_path)
        after_cpp = len(parses)
        shared = analyze_objc(tmp_path)
    finally:
        set_file_index(None)
    assert len(parses) == after_cpp  # the ObjC run parsed nothing again
    key = lambda r: sorted((e.src, e.dst, e.edge_type, e.line) for e in r.edges)  # noqa: E731
    assert key(shared) == key(alone)
    cpp_ids = {s.id for s in cpp_result.symbols}
    sends = [e for e in shared.edges if e.edge_type == "calls" and e.src.startswith("cpp:")]
    assert sends and all(e.src in cpp_ids for e in sends)


def test_an_objc_run_first_keeps_its_reading_for_the_cpp_run(tmp_path: Path) -> None:
    """Whichever analyzer comes first computes the record, by the same parse
    and symbol pass; the C++ run then finds it kept and keeps its own result."""
    from hypergumbo_core.discovery import FileIndex, set_file_index

    _write(tmp_path, _SHARED_TREE)
    set_file_index(FileIndex.build(tmp_path))
    try:
        objc_first = analyze_objc(tmp_path)
        cpp_result = analyze_cpp(tmp_path)
    finally:
        set_file_index(None)
    cpp_ids = {s.id for s in cpp_result.symbols}
    sends = [e for e in objc_first.edges if e.edge_type == "calls" and e.src.startswith("cpp:")]
    assert sends and all(e.src in cpp_ids for e in sends)
