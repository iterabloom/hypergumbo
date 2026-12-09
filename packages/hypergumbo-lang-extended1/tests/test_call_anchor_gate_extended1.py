# SPDX-License-Identifier: AGPL-3.0-or-later
"""INV-midag's cross-language gate for hypergumbo-lang-extended1: every analyzer that finds a
call's enclosing function is classified, so none can drift silently.

The same gate as hypergumbo-lang-mainstream's test_call_anchor_gate.py; see its
docstring for the statement and the mechanism. It enumerates every module in
this package that DEFINES an enclosing-function lookup or emits a ``calls``
edge. Each must be VERIFIED
(named containment test, which runs the analyzer on a same-named-declarations
fixture) or UNVERIFIED (the residual row). The UNVERIFIED half is bookkeeping,
not a check: it records that nobody has looked, so a new analyzer cannot arrive
unclassified and read as covered.
"""
from __future__ import annotations

import re
from pathlib import Path

from hypergumbo_core.analyze.edge_source import unemitted_edge_sources


_SRC = Path(__file__).resolve().parents[1] / "src" / "hypergumbo_lang_extended1"
_LOOKUP = re.compile(r"^def _(?:get|find)_enclosing_(?:function|method|callable)\w*\(", re.M)
#: A module that emits a ``calls`` edge anchors it somewhere, whatever its lookup
#: is called. The name pattern alone missed 25 such modules (WI-tosum).
_CALLS = re.compile(r"""edge_type=["']calls["']""")

#: module -> ("verified", "test_module::test_name") | ("unverified", row id)
CLASSIFIED: dict[str, tuple[str, str]] = {
    "d_lang": ("verified", "test_call_anchor_gate_extended1::test_d_lang_same_named_callables"),
    "fennel": ("verified", "test_call_anchor_gate_extended1::test_fennel_same_named_callables"),
    "twig": ("verified", "test_call_anchor_gate_extended1::test_twig_macro_callers"),
    "vhdl": ("verified", "test_call_anchor_gate_extended1::test_vhdl_same_named_callables"),
    "fish": ("verified", "test_call_anchor_gate_extended1::test_fish_same_named_callables"),
    "gdscript": ("verified", "test_call_anchor_gate_extended1::test_gdscript_same_named_callables"),
    "gleam": ("verified", "test_call_anchor_gate_extended1::test_gleam_same_named_callables"),
    "hack": ("verified", "test_call_anchor_gate_extended1::test_hack_same_named_callables"),
    "janet": ("verified", "test_call_anchor_gate_extended1::test_janet_same_named_callables"),
    "llvm_ir": ("verified", "test_call_anchor_gate_extended1::test_llvm_ir_same_named_callables"),
    "nim": ("verified", "test_call_anchor_gate_extended1::test_nim_same_named_callables"),
    "odin": ("verified", "test_call_anchor_gate_extended1::test_odin_same_named_callables"),
    "pascal": ("verified", "test_call_anchor_gate_extended1::test_pascal_same_named_callables"),
    "pony": ("verified", "test_call_anchor_gate_extended1::test_pony_same_named_callables"),
    "solidity": ("verified", "test_call_anchor_gate_extended1::test_solidity_same_named_callables"),
    "v_lang": ("verified", "test_call_anchor_gate_extended1::test_v_lang_same_named_callables"),
    "verilog": ("verified", "test_call_anchor_gate_extended1::test_verilog_same_named_callables"),
    "ada": ("unverified", "WI-tosum"),
    "apex": ("unverified", "WI-tosum"),
    "asm": ("unverified", "WI-tosum"),
    "circom": ("unverified", "WI-tosum"),
    "cobol": ("unverified", "WI-tosum"),
    "haxe": ("unverified", "WI-tosum"),
    "jsonnet": ("unverified", "WI-tosum"),
    "luau": ("unverified", "WI-tosum"),
    "tcl": ("unverified", "WI-tosum"),
    "wolfram": ("unverified", "WI-tosum"),
    "zig": ("unverified", "WI-tosum"),
}


def _modules_with_a_lookup() -> set[str]:
    """Every module that defines an enclosing lookup by the conventional name, or
    emits a ``calls`` edge. A literal ``edge_type="calls"`` is what the second
    pattern sees; a module that spells the type through a variable is not seen."""
    found = set()
    for p in _SRC.glob("*.py"):
        text = p.read_text(encoding="utf-8")
        if _LOOKUP.search(text) or _CALLS.search(text):
            found.add(p.stem)
    return found


def test_every_enclosing_lookup_is_classified() -> None:
    found = _modules_with_a_lookup()
    assert "solidity" in found, "reach: the scan must see a known lookup"
    assert found == set(CLASSIFIED), (
        f"unclassified: {sorted(found - set(CLASSIFIED))}; "
        f"stale: {sorted(set(CLASSIFIED) - found)}")


def _assert_contained(result, calls: list[int]) -> None:
    """Reach first: a call edge credited to a callable (not the file) at every
    expected line. Then containment: every call edge's src span holds its line.
    And no edge's src dangles: it is an emitted symbol or the file anchor
    (``unemitted_edge_sources``, WI-sigit), so an edge drawn from a declaration
    the analyzer never emitted cannot pass the containment check by being
    skipped."""
    assert unemitted_edge_sources(result.symbols, result.edges) == []
    by_id = {s.id: s for s in result.symbols}
    anchors = [
        (by_id[e.src].name, by_id[e.src].span.start_line, by_id[e.src].span.end_line, e.line)
        for e in result.edges
        if e.edge_type == "calls" and e.line and e.src in by_id and by_id[e.src].kind != "file"
    ]
    assert {a[3] for a in anchors} >= set(calls), anchors  # reach
    for name, start, end, line in anchors:
        assert start <= line <= end, (name, start, end, line)


def test_d_lang_same_named_callables(tmp_path: Path) -> None:
    """Same-named shape: an overload pair, and one method name in two classes that is also
    a free function's. Its calls went to the last same-named declaration until the
    lookup keyed on position (WI-mapor)."""
    from hypergumbo_lang_extended1.d_lang import analyze_d

    (tmp_path / "a.d").write_text("""\
void one() {}
void two() {}
void run(int x) {
    one();
}
void run(string s) {
    two();
}
class A {
    void three() {}
    void run() {
        one();
    }
}
class B {
    void four() {}
    void run() {
        two();
    }
}
""")
    _assert_contained(analyze_d(tmp_path), [4, 7, 12, 18])


def test_vhdl_same_named_callables(tmp_path: Path) -> None:
    """Same-named shape: two overloads of one function in a package body, each
    calling another function."""
    from hypergumbo_lang_extended1.vhdl import analyze_vhdl_files

    (tmp_path / "p.vhd").write_text(
        "package p is\nend package;\npackage body p is\n"
        "  function one return integer is begin return 1; end function;\n"
        "  function two return integer is begin return 2; end function;\n"
        "  function run(a : integer) return integer is\n  begin\n    return one;\n  end function;\n"
        "  function run(a : integer; b : integer) return integer is\n  begin\n    return two;\n  end function;\n"
        "end package body;\n"
    )
    _assert_contained(analyze_vhdl_files(tmp_path), [8, 12])


def test_twig_macro_callers(tmp_path: Path) -> None:
    """Same-named shape: none (a template declares a macro name once); this pins
    which macro a call is credited to.

    Not ``_assert_contained``: a Twig macro symbol spans its ``{% macro %}`` tag line
    only, and widening a span moves the node id, so a call in the body is outside
    every span. The caller is the innermost open macro; this pins it by name and
    that no edge source dangles."""
    from hypergumbo_lang_extended1.twig import analyze_twig

    (tmp_path / "a.twig").write_text(
        "{% macro one() %}1{% endmacro %}\n{% macro two() %}2{% endmacro %}\n"
        "{% macro run() %}\n  {{ _self.one() }}\n{% endmacro %}\n"
        "{% macro walk() %}\n  {{ _self.two() }}\n{% endmacro %}\n"
    )
    result = analyze_twig(tmp_path)
    assert unemitted_edge_sources(result.symbols, result.edges) == []
    by_id = {s.id: s for s in result.symbols}
    callers = sorted(
        (e.line, by_id[e.src].name, e.dst.split(":")[-2])
        for e in result.edges
        if e.edge_type == "calls" and e.src in by_id and by_id[e.src].kind == "macro"
    )
    assert callers == [(4, "run", "one"), (7, "walk", "two")], callers


def test_fennel_same_named_callables(tmp_path: Path) -> None:
    """Same-named shape: a top-level ``fn`` repeated. It measured correct when first
    checked (WI-mapor); this pins it."""
    from hypergumbo_lang_extended1.fennel import analyze_fennel

    (tmp_path / "a.fnl").write_text("""\
(fn one [] 1)
(fn two [] 2)
(fn run []
  (one))
(fn run []
  (two))
""")
    _assert_contained(analyze_fennel(tmp_path), [4, 6])


def test_fish_same_named_callables(tmp_path: Path) -> None:
    """Same-named shape: a function defined twice (the later definition wins when it runs).
    Its calls went to the last same-named declaration until the lookup keyed on position
    (WI-mapor)."""
    from hypergumbo_lang_extended1.fish import analyze_fish

    (tmp_path / "a.fish").write_text("""\
function one
end
function two
end
function run
    one
end
function run
    if true
        two
    end
end
""")
    # The second body nests its call in an ``if``, so the walk climbs past a
    # node that is not a function before it reaches one.
    _assert_contained(analyze_fish(tmp_path), [6, 10])


def test_gdscript_same_named_callables(tmp_path: Path) -> None:
    """Same-named shape: one method name in two inner classes. Its calls went to the last
    same-named declaration until the lookup keyed on position (WI-mapor)."""
    from hypergumbo_lang_extended1.gdscript import analyze_gdscript

    (tmp_path / "a.gd").write_text("""\
extends Node

class A:
\tfunc one():
\t\tpass
\tfunc run():
\t\tone()

class B:
\tfunc two():
\t\tpass
\tfunc run():
\t\ttwo()
""")
    _assert_contained(analyze_gdscript(tmp_path), [7, 13])


def test_gleam_same_named_callables(tmp_path: Path) -> None:
    """Same-named shape: none: a function name is unique per module, so this pins
    containment. It measured correct when first checked (WI-mapor); this pins it."""
    from hypergumbo_lang_extended1.gleam import analyze_gleam

    (tmp_path / "a.gleam").write_text("""\
pub fn one() { 1 }
pub fn two() { 2 }
pub fn run() {
  one()
  two()
}
""")
    _assert_contained(analyze_gleam(tmp_path), [4, 5])


def test_hack_same_named_callables(tmp_path: Path) -> None:
    """Same-named shape: one method name in two classes. It measured correct when first
    checked (WI-mapor); this pins it."""
    from hypergumbo_lang_extended1.hack import analyze_hack

    (tmp_path / "a.hack").write_text("""\
<?hh
class A {
  public function one(): void {}
  public function run(): void {
    $this->one();
  }
}
class B {
  public function two(): void {}
  public function run(): void {
    $this->two();
  }
}
""")
    _assert_contained(analyze_hack(tmp_path), [5, 11])


def test_janet_same_named_callables(tmp_path: Path) -> None:
    """Same-named shape: a top-level ``defn`` repeated. It measured correct when first
    checked (WI-mapor); this pins it."""
    from hypergumbo_lang_extended1.janet import analyze_janet

    (tmp_path / "a.janet").write_text("""\
(defn one [] 1)
(defn two [] 2)
(defn run []
  (one))
(defn run []
  (two))
""")
    _assert_contained(analyze_janet(tmp_path), [4, 6])


def test_llvm_ir_same_named_callables(tmp_path: Path) -> None:
    """Same-named shape: none: a global name is unique per module, so this pins
    containment. It measured correct when first checked (WI-mapor); this pins it."""
    from hypergumbo_lang_extended1.llvm_ir import analyze_llvm_ir

    (tmp_path / "a.ll").write_text("""\
define void @one() {
  ret void
}
define void @two() {
  ret void
}
define void @run() {
  call void @one()
  call void @two()
  ret void
}
""")
    _assert_contained(analyze_llvm_ir(tmp_path), [8, 9])


def test_nim_same_named_callables(tmp_path: Path) -> None:
    """Same-named shape: an overload pair. Also the exported shape: ``proc api*`` wraps its
    name in an ``exported_symbol`` node, so a lookup reading the name found no enclosing
    proc and dropped every call from a module's public API (WI-bujar). Both went away when
    the lookup keyed on position."""
    from hypergumbo_lang_extended1.nim import analyze_nim

    (tmp_path / "a.nim").write_text("""\
proc one(): int = 1
proc two(): int = 2
proc run(x: int): int =
  one()
proc run(s: string): int =
  two()
proc api*(x: int): int =
  one()
func pure*(): int = two()
method act*(x: int): int {.base.} =
  one()
proc outer*(): int =
  proc inner(): int = two()
  inner()
""")
    _assert_contained(analyze_nim(tmp_path), [4, 6, 8, 9, 11, 13, 14])


def test_odin_same_named_callables(tmp_path: Path) -> None:
    """Same-named shape: a nested procedure of one name in two procedures. It measured
    correct when first checked (WI-mapor); this pins it."""
    from hypergumbo_lang_extended1.odin import analyze_odin

    (tmp_path / "a.odin").write_text("""\
package main

one :: proc() {}
two :: proc() {}

outer1 :: proc() {
\tinner :: proc() {
\t\tone()
\t}
\tinner()
}

outer2 :: proc() {
\tinner :: proc() {
\t\ttwo()
\t}
\tinner()
}
""")
    _assert_contained(analyze_odin(tmp_path), [8, 15])


def test_pascal_same_named_callables(tmp_path: Path) -> None:
    """Same-named shape: an ``overload`` pair. It measured correct when first checked (WI-
    mapor); this pins it."""
    from hypergumbo_lang_extended1.pascal import analyze_pascal

    (tmp_path / "a.pas").write_text("""\
program P;

procedure One; begin end;
procedure Two; begin end;

procedure Run(X: Integer); overload;
begin
  One();
end;

procedure Run(S: String); overload;
begin
  Two();
end;

begin
end.
""")
    _assert_contained(analyze_pascal(tmp_path), [8, 13])


def test_solidity_same_named_callables(tmp_path: Path) -> None:
    """Same-named shape: one function name in two contracts. It measured correct when first
    checked (WI-mapor); this pins it."""
    from hypergumbo_lang_extended1.solidity import analyze_solidity

    (tmp_path / "a.sol").write_text("""\
pragma solidity ^0.8.0;
contract A {
    function one() internal {}
    function run() public {
        one();
    }
}
contract B {
    function two() internal {}
    function run() public {
        two();
    }
}
""")
    _assert_contained(analyze_solidity(tmp_path), [5, 11])


def test_v_lang_same_named_callables(tmp_path: Path) -> None:
    """Same-named shape: one method name on two structs. It measured correct when first
    checked (WI-mapor); this pins it."""
    from hypergumbo_lang_extended1.v_lang import analyze_v

    (tmp_path / "a.v").write_text("""\
module main

struct A {}
struct B {}

fn one() {}
fn two() {}

fn (a A) run() {
\tone()
}

fn (b B) run() {
\ttwo()
}
""")
    _assert_contained(analyze_v(tmp_path), [10, 14])


def test_verilog_same_named_callables(tmp_path: Path) -> None:
    """Same-named shape: a function ``run`` in each of two modules of one file,
    each calling another function of its own module. The caller is found by
    position (the innermost enclosing task or function), so each call is
    credited to the ``run`` that holds it."""
    from hypergumbo_lang_extended1.verilog import analyze_verilog_files

    (tmp_path / "two.v").write_text("""\
module a;
  function integer one; input x; one = x; endfunction
  function integer run; input x;
    run = one(x);
  endfunction
endmodule
module b;
  function integer two; input x; two = x; endfunction
  function integer run; input x;
    run = two(x);
  endfunction
endmodule
""")
    result = analyze_verilog_files(tmp_path)
    _assert_contained(result, [4, 10])
    by_id = {s.id: s for s in result.symbols}
    callers = sorted(
        (by_id[e.src].span.start_line, by_id[e.dst].name)
        for e in result.edges if e.edge_type == "calls")
    assert callers == [(3, "one"), (9, "two")], callers


def test_pony_same_named_callables(tmp_path: Path) -> None:
    """Same-named shape: one behaviour name on two actors of one file, and
    ``actor Main`` / ``new create`` declared in two files (every Pony program has
    them). The lookup was by name in the repository-wide registry, so a second
    file's ``Main.create`` calls went to the first's (WI-rokus)."""
    from hypergumbo_lang_extended1.pony import analyze_pony

    (tmp_path / "a.pony").write_text("""\
actor Main
  new create(env: Env) =>
    None

  be run() =>
    one()

  fun one() => None

actor Other
  be run() =>
    two()

  fun two() => None
""")
    (tmp_path / "b.pony").write_text("""\
actor Main
  new create(env: Env) =>
    one()
    one()
    one()
    one()
    one()
    one()

  fun one() => None
""")
    result = analyze_pony(tmp_path)
    _assert_contained(result, [3, 4, 5, 6, 7, 8, 6, 12])
    by_id = {s.id: s for s in result.symbols}
    # Containment cannot see a cross-FILE swap whose spans overlap: the paths can.
    for e in result.edges:
        if e.edge_type == "calls":
            assert by_id[e.src].path == by_id[e.dst].path, e
