# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/objc.py
"""A C function in an Objective-C file is a symbol (WI-rivin part 3).

``int helper(int x) { return x; }`` in a ``.m`` emitted nothing: the ObjC
analyzer read classes, protocols, methods and properties only, and a send in
a C function was anchored on the class around it or on the file. The
function is now a ``function`` symbol, named by its declarator, outside a
class (a C function written inside an ``@implementation`` is a free
function), and the sends in it are drawn from it. A macro-call shape names
nothing, nor does a definition with no function declarator: parse recovery
read the tail of a CocoaLumberjack method header (``... forClass:(Class)
aClass { .. }``) as ``Class)aClass { .. }``, which is no function. A guarded alternative is told apart as a method is (the branch is
in the id).
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.objc import analyze_objc


_SOURCE = """\
int helper(int x) { return x; }
@implementation Foo
- (int)go { return 1; }
static void inside(Foo *f) { [f go]; }
@end
#ifdef FAST
int pick(void) { return 1; }
#else
int pick(void) { return 2; }
#endif
int PFX(cpu_test)(void) { return 0; }
Class)aClass {
    [aClass go];
}
"""


def test_c_functions_are_symbols_and_anchor_their_sends(tmp_path: Path) -> None:
    (tmp_path / "a.m").write_text(_SOURCE)
    result = analyze_objc(tmp_path)
    funcs = [s for s in result.symbols if s.kind == "function"]
    assert sorted(s.name for s in funcs) == ["helper", "inside", "pick", "pick"]
    assert all(s.stable_id for s in funcs)
    picks = [s.stable_id for s in funcs if s.name == "pick"]
    assert len(set(picks)) == 2
    assert [s.name for s in result.symbols if s.kind == "method"] == ["Foo.go"]
    inside = next(s for s in funcs if s.name == "inside")
    sends = [e for e in result.edges if e.edge_type == "calls" and e.line == 4]
    assert sends and {e.src for e in sends} == {inside.id}
