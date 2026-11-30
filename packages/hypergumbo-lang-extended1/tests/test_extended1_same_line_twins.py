# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/d_lang.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/solidity.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/pascal.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/tcl.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/apex.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/ada.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/wolfram.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/janet.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/fennel.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/luau.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/jsonnet.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/prisma.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/haxe.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/gdscript.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/odin.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/bibtex.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/capnp.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/circom.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/cobol.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/fish.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/gleam.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/hack.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/lean.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/llvm_ir.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/pony.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/smithy.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/sparql.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/tlaplus.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/twig.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/v_lang.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/verilog.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/vhdl.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/zig.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/kdl.py
"""Two declarations with one name and one kind on one line get two node ids.

A node id is ``language:path:lines:name:kind``, so two same-name same-kind
declarations on one line (two overloads) held ONE id: the validator reported
it as held by two nodes, an edge could not tell them apart, and the second's
syntax node replaced the first's in ``node_for_symbol`` (WI-jizus). These
analyzers register each symbol with ``FileAnalysis.add_symbol``: the first
keeps the plain id, a later twin carries ``@<its start column>`` (ADR-0036
Ruling 1 as amended). The same checks as the mainstream package's
``test_same_line_twins.py``: ids, each twin's own calls, and a control on
separate lines whose ids stay plain and whose stable ids, shape ids and
docstrings equal the twins'.
"""
from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from hypergumbo_core.analyze.base import id_with_column

# (analyzer module, function, file, one-line source, the same declarations on
# lines of their own, pairs: (name, kind, line, first's callees, twin's callees)).
_CASES = [
    ("d_lang", "analyze_d", "a.d",
     "void a(){}\nvoid b(){}\nvoid f(){ a(); } void f(int x){ b(); }\n",
     "void a(){}\nvoid b(){}\nvoid f(){ a(); }\nvoid f(int x){ b(); }\n",
     [("f", "function", 3, {"a"}, {"b"})]),
    ("solidity", "analyze_solidity", "a.sol",
     "pragma solidity ^0.8.0;\ncontract C { function a() public {} function b() public {}\n"
     " function f() public { a(); } function f(uint x) public { b(); } }\n",
     "pragma solidity ^0.8.0;\ncontract C { function a() public {} function b() public {}\n"
     " function f() public { a(); }\n function f(uint x) public { b(); } }\n",
     [("C.f", "method", 3, {"C.a"}, {"C.b"})]),
    ("pascal", "analyze_pascal", "a.pas",
     "program P;\nprocedure A; begin end;\nprocedure B; begin end;\n"
     "procedure F; begin A; end; procedure F(x: Integer); begin B; end;\nbegin end.\n",
     "program P;\nprocedure A; begin end;\nprocedure B; begin end;\n"
     "procedure F; begin A; end;\nprocedure F(x: Integer); begin B; end;\nbegin end.\n",
     [("F", "function", 4, {"A"}, {"B"})]),
    # Redefinition on one line: legal, the later one wins at run time.
    ("tcl", "analyze_tcl", "a.tcl",
     "proc a {} {}\nproc b {} {}\nproc f {} { a }; proc f {} { b }\n",
     "proc a {} {}\nproc b {} {}\nproc f {} { a }\nproc f {} { b }\n",
     [("f", "function", 3, {"a"}, {"b"})]),
]


def _analyze(module: str, function: str, root: Path, name: str, text: str):
    root.mkdir(parents=True)
    (root / name).write_text(text)
    mod = importlib.import_module(f"hypergumbo_lang_extended1.{module}")
    return getattr(mod, function)(root)


def _in_order(result, name: str, kind: str):
    return sorted((s for s in result.symbols if s.name == name and s.kind == kind),
                  key=lambda s: (s.span.start_line, s.span.start_col))


def _calls_from(result, src: str) -> set[str]:
    return {e.dst.rsplit(":", 2)[1] for e in result.edges
            if e.edge_type == "calls" and e.src == src}


@pytest.mark.parametrize("case", _CASES, ids=[c[0] for c in _CASES])
def test_same_line_twins_get_two_ids_and_their_own_edges(case, tmp_path: Path) -> None:
    module, function, name, text, _apart, pairs = case
    result = _analyze(module, function, tmp_path / "r", name, text)
    for sym_name, kind, line, first_calls, twin_calls in pairs:
        pair = [s for s in _in_order(result, sym_name, kind) if s.span.start_line == line]
        assert len(pair) == 2, [s.id for s in pair]  # reach
        first, twin = pair
        assert "@" not in first.id.rsplit(":", 2)[1]
        assert twin.id == id_with_column(first.id, twin.span.start_col)
        assert _calls_from(result, first.id) == first_calls, sym_name
        assert _calls_from(result, twin.id) == twin_calls, sym_name
    ids = [s.id for s in result.symbols]
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize("case", _CASES, ids=[c[0] for c in _CASES])
def test_declarations_on_two_lines_are_unchanged(case, tmp_path: Path) -> None:
    module, function, name, text, apart, pairs = case
    one = _analyze(module, function, tmp_path / "one", name, text)
    two = _analyze(module, function, tmp_path / "two", name, apart)
    for sym_name, kind, _line, _f, _t in pairs:
        def facts(syms):
            return [(s.stable_id, s.shape_id, s.docstring) for s in syms]
        assert len(_in_order(two, sym_name, kind)) == 2  # reach
        assert facts(_in_order(one, sym_name, kind)) == facts(_in_order(two, sym_name, kind))
        assert all("@" not in s.id for s in _in_order(two, sym_name, kind))


# (analyzer module, function, file, one-line source, the same source with each
# later twin moved to a line of its own, the (name, kind, line) of each pair).
# Each pair is the only two symbols of its name and kind in the file, so the
# separate-lines control gives each twin's own calls, stable id, shape id and
# docstring: the one-line twins must match it, in order.
_CONTROLLED = [
    ('apex', 'analyze_apex', 'A.cls',
     'public class A { void a() {} void b() {}\n void m() { a(); } void m(Integer x) { b(); } }\n',
     'public class A { void a() {} void b() {}\n void m() { a(); }\n void m(Integer x) { b(); } }\n',
     [('A.m', 'method', 2)]),
    ('ada', 'analyze_ada', 'p.adb',
     'package body P is\nprocedure A is begin null; end A;\nprocedure B is begin null; end B;\nprocedure F is begin A; end F; procedure F (X : Integer) is begin B; end F;\nend P;\n',
     'package body P is\nprocedure A is begin null; end A;\nprocedure B is begin null; end B;\nprocedure F is begin A; end F;\nprocedure F (X : Integer) is begin B; end F;\nend P;\n',
     [('F', 'procedure', 4)]),
    ('wolfram', 'analyze_wolfram', 'a.wl',
     'a[] := 1\nb[] := 2\nf[x_] := a[]; f[x_, y_] := b[]\n',
     'a[] := 1\nb[] := 2\nf[x_] := a[];\nf[x_, y_] := b[]\n',
     [('f', 'function', 3)]),
    ('janet', 'analyze_janet', 'a.janet',
     '(defn a [] 1)\n(defn b [] 2)\n(defn f [] (a)) (defn f [] (b))\n',
     '(defn a [] 1)\n(defn b [] 2)\n(defn f [] (a))\n(defn f [] (b))\n',
     [('f', 'function', 3)]),
    ('fennel', 'analyze_fennel', 'a.fnl',
     '(fn a [] 1)\n(fn b [] 2)\n(fn f [] (a)) (fn f [] (b))\n',
     '(fn a [] 1)\n(fn b [] 2)\n(fn f [] (a))\n(fn f [] (b))\n',
     [('f', 'function', 3)]),
    ('luau', 'analyze_luau', 'a.luau',
     'function a() end\nfunction b() end\nfunction f() a() end function f() b() end\n',
     'function a() end\nfunction b() end\nfunction f() a() end\nfunction f() b() end\n',
     [('f', 'function', 3)]),
    ('jsonnet', 'analyze_jsonnet', 'a.jsonnet',
     'local a = 1; local a = 2;\n{x: a}\n',
     'local a = 1;\nlocal a = 2;\n{x: a}\n',
     [('a', 'variable', 1)]),
    ('prisma', 'analyze_prisma', 'a.prisma',
     'model A { id Int @id } model A { id Int @id }\n',
     'model A { id Int @id }\nmodel A { id Int @id }\n',
     [('A', 'class', 1)]),
    ('haxe', 'analyze_haxe', 'A.hx',
     'class A { function a() {} function b() {}\n function m() { a(); } function m() { b(); } }\n',
     'class A { function a() {} function b() {}\n function m() { a(); }\n function m() { b(); } }\n',
     [('A.m', 'function', 2)]),
    ('gdscript', 'analyze_gdscript', 'a.gd',
     'func a():\n\tpass\nvar x = 1; var x = 2\n',
     'func a():\n\tpass\nvar x = 1;\nvar x = 2\n',
     [('x', 'variable', 3)]),
    ('odin', 'analyze_odin', 'a.odin',
     'package a\na :: proc() {}\nb :: proc() {}\nf :: proc() { a() }; f :: proc() { b() }\n',
     'package a\na :: proc() {}\nb :: proc() {}\nf :: proc() { a() };\nf :: proc() { b() }\n',
     [('f', 'function', 4)]),
    ('bibtex', 'analyze_bibtex', 'a.bib',
     '@article{k, title={x}} @article{k, title={y}}\n',
     '@article{k, title={x}}\n@article{k, title={y}}\n',
     [('k', 'entry', 1)]),
    ('capnp', 'analyze_capnp', 'a.capnp',
     '@0xdbb9ad1f14bf0b36;\nstruct A {} struct A {}\n',
     '@0xdbb9ad1f14bf0b36;\nstruct A {}\nstruct A {}\n',
     [('A', 'struct', 2)]),
    ('circom', 'analyze_circom', 'a.circom',
     'pragma circom 2.0.0;\ntemplate A() {} template A() {}\n',
     'pragma circom 2.0.0;\ntemplate A() {}\ntemplate A() {}\n',
     [('A', 'class', 2)]),
    ('cobol', 'analyze_cobol', 'a.cob',
     '       IDENTIFICATION DIVISION.\n       PROGRAM-ID. P.\n       PROCEDURE DIVISION.\n       A. DISPLAY 1. A. DISPLAY 2.\n',
     '       IDENTIFICATION DIVISION.\n       PROGRAM-ID. P.\n       PROCEDURE DIVISION.\n       A. DISPLAY 1.\n       A. DISPLAY 2.\n',
     [('A', 'paragraph', 4)]),
    ('fish', 'analyze_fish', 'a.fish',
     'function a; end\nfunction b; end\nfunction f; a; end; function f; b; end\n',
     'function a; end\nfunction b; end\nfunction f; a; end;\nfunction f; b; end\n',
     [('f', 'function', 3)]),
    ('gleam', 'analyze_gleam', 'a.gleam',
     'pub fn a() { 1 }\npub fn b() { 2 }\npub fn f() { a() } pub fn f() { b() }\n',
     'pub fn a() { 1 }\npub fn b() { 2 }\npub fn f() { a() }\npub fn f() { b() }\n',
     [('f', 'function', 3)]),
    ('hack', 'analyze_hack', 'a.hack',
     '<?hh\nfunction a(): void {}\nfunction b(): void {}\nfunction f(): void { a(); } function f(): void { b(); }\n',
     '<?hh\nfunction a(): void {}\nfunction b(): void {}\nfunction f(): void { a(); }\nfunction f(): void { b(); }\n',
     [('f', 'function', 4)]),
    ('lean', 'analyze_lean', 'a.lean',
     'def a : Nat := 1\ndef b : Nat := 2\ndef f : Nat := a def f : Nat := b\n',
     'def a : Nat := 1\ndef b : Nat := 2\ndef f : Nat := a\ndef f : Nat := b\n',
     [('f', 'function', 3)]),
    ('llvm_ir', 'analyze_llvm_ir', 'a.ll',
     'define void @a() { ret void }\ndefine void @b() { ret void }\ndefine void @f() { call void @a() ret void } define void @f() { call void @b() ret void }\n',
     'define void @a() { ret void }\ndefine void @b() { ret void }\ndefine void @f() { call void @a() ret void }\ndefine void @f() { call void @b() ret void }\n',
     [('f', 'function', 3)]),
    ('pony', 'analyze_pony', 'a.pony',
     'actor A\n  fun a() => None\n  fun b() => None\n  fun f() => a() fun f() => b()\n',
     'actor A\n  fun a() => None\n  fun b() => None\n  fun f() => a()\n  fun f() => b()\n',
     [('A.f', 'method', 4)]),
    ('smithy', 'analyze_smithy', 'a.smithy',
     'namespace a\nstructure A {} structure A {}\n',
     'namespace a\nstructure A {}\nstructure A {}\n',
     [('a#A', 'struct', 2)]),
    ('sparql', 'analyze_sparql', 'a.sparql',
     'PREFIX a: <http://x/> PREFIX a: <http://y/>\nSELECT * WHERE { ?s ?p ?o }\n',
     'PREFIX a: <http://x/>\nPREFIX a: <http://y/>\nSELECT * WHERE { ?s ?p ?o }\n',
     [('a', 'prefix', 1)]),
    ('tlaplus', 'analyze_tlaplus', 'M.tla',
     '---- MODULE M ----\na == 1\nb == 2\nf == a f == b\n====\n',
     '---- MODULE M ----\na == 1\nb == 2\nf == a\nf == b\n====\n',
     [('f', 'operator', 4)]),
    ('twig', 'analyze_twig', 'a.twig',
     '{% block a %}{% endblock %}{% block a %}{% endblock %}\n',
     '{% block a %}{% endblock %}\n{% block a %}{% endblock %}\n',
     [('a', 'block', 1)]),
    ('v_lang', 'analyze_v', 'a.v',
     'fn a() {}\nfn b() {}\nfn f() { a() } fn f() { b() }\n',
     'fn a() {}\nfn b() {}\nfn f() { a() }\nfn f() { b() }\n',
     [('f', 'function', 3)]),
    ('verilog', 'analyze_verilog_files', 'a.sv',
     'module m; endmodule module m; endmodule\n',
     'module m; endmodule\nmodule m; endmodule\n',
     [('m', 'module', 1)]),
    ('vhdl', 'analyze_vhdl_files', 'a.vhd',
     'entity e is end entity; entity e is end entity;\n',
     'entity e is end entity;\nentity e is end entity;\n',
     [('e', 'entity', 1)]),
    ('zig', 'analyze_zig', 'a.zig',
     'fn a() void {}\nfn b() void {}\nfn f() void { a(); } fn f() void { b(); }\n',
     'fn a() void {}\nfn b() void {}\nfn f() void { a(); }\nfn f() void { b(); }\n',
     [('f', 'function', 3)]),
    ('kdl', 'analyze_kdl', 'a.kdl',
     'a 1; a 2; b 3\n',
     'a 1;\na 2; b 3\n',
     [('a', 'node', 1)]),
]


@pytest.mark.parametrize("case", _CONTROLLED, ids=[c[0] for c in _CONTROLLED])
def test_same_line_twins_match_their_separate_line_control(case, tmp_path: Path) -> None:
    module, function, name, text, apart, pairs = case
    one = _analyze(module, function, tmp_path / "one", name, text)
    two = _analyze(module, function, tmp_path / "two", name, apart)
    ids = [s.id for s in one.symbols]
    assert len(ids) == len(set(ids))
    for sym_name, kind, line in pairs:
        twins = _in_order(one, sym_name, kind)
        controls = _in_order(two, sym_name, kind)
        assert len(twins) == 2 and len(controls) == 2  # reach
        first, twin = twins
        assert first.span.start_line == twin.span.start_line == line
        assert "@" not in first.id.rsplit(":", 2)[1]
        assert twin.id == id_with_column(first.id, twin.span.start_col)
        assert all("@" not in s.id for s in controls)
        # Each fixture's first declaration calls ``a`` and the later one ``b``:
        # neither may carry the other's call (a caller found by NAME gives
        # both to one, on separate lines too, so the control alone cannot see it).
        assert "b" not in {n.rsplit(".", 1)[-1].lower() for n in _calls_from(one, first.id)}
        assert "a" not in {n.rsplit(".", 1)[-1].lower() for n in _calls_from(one, twin.id)}
        for got, want in zip(twins, controls, strict=True):
            assert _calls_from(one, got.id) == _calls_from(two, want.id), got.id
            assert (got.stable_id, got.shape_id, got.docstring) == (
                want.stable_id, want.shape_id, want.docstring), got.id
