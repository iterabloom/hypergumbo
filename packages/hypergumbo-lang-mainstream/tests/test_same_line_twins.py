# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/py.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/java.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/kotlin.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/scala.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/groovy.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/csharp.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/c.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/ruby.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/lua.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/perl.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/bash.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/powershell.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/php.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/go.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/rust.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/sql.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/objc.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cmake.py
"""Two declarations with one name and one kind on one line get two node ids.

A node id is ``language:path:lines:name:kind``, so two same-name same-kind
declarations on one line held ONE id: the validator reported it as held by
two nodes and an edge could not tell them apart (WI-jizus). The analyzers
that can produce such a pair run the shared ``distinguish_same_line_id(s)``
/ ``FileAnalysis.add_symbol`` before any edge reads an id: the first keeps
the plain id, a later twin carries ``@<its start column>`` (ADR-0036 Ruling 1
as amended).

Each test runs the real analyzer, checks reach (two symbols), the ids, each
twin's own edges, and a control with the two declarations on two lines,
whose ids stay plain and whose stable ids equal the twins' (a stable id does
not read the node id).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.analyze.base import id_with_column
from hypergumbo_lang_mainstream.py import analyze_python


def _pair(symbols, name: str, kind: str, line: int):
    """The two symbols ``name`` / ``kind`` that start on ``line``, by column."""
    found = sorted(
        (s for s in symbols
         if s.name == name and s.kind == kind and s.span.start_line == line),
        key=lambda s: s.span.start_col,
    )
    assert len(found) == 2, [s.id for s in found]  # reach
    first, twin = found
    assert "@" not in first.id.rsplit(":", 2)[1]
    assert twin.id == id_with_column(first.id, twin.span.start_col)
    return first, twin


def _write(root: Path, name: str, text: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text)
    return root


_PY = (
    "def f(): return 1\n"
    "def g(): return 2\n"
    "x = f(); x = g()\n"
    "_, a, _ = (f(), 1, g())\n"
    "class A:\n"
    "    y = f(); y = g()\n"
    "print(x, A.y)\n"
)
_PY_APART = (
    "def f(): return 1\n"
    "def g(): return 2\n"
    "x = f()\n"
    "x = g()\n"
    "_, a, _ = (f(), 1, g())\n"
    "class A:\n"
    "    y = f()\n"
    "    y = g()\n"
    "print(x, A.y)\n"
)


def test_python_same_line_bindings_and_fields_get_two_ids(tmp_path: Path) -> None:
    result = analyze_python(_write(tmp_path / "r", "p.py", _PY))
    x1, x2 = _pair(result.symbols, "x", "variable", 3)
    assert x2.id.endswith(":3-3:x@9:variable")
    u1, u2 = _pair(result.symbols, "_", "variable", 4)
    assert u2.id.endswith(":4-4:_@6:variable")
    y1, y2 = _pair(result.symbols, "A.y", "field", 6)
    assert y2.id.endswith(":6-6:A.y@13:field")
    ids = [s.id for s in result.symbols]
    assert len(ids) == len(set(ids))
    # ``a`` has no twin: plain.
    assert [s.id.rsplit(":", 2)[1] for s in result.symbols if s.name == "a"] == ["a"]
    # The read of ``x`` resolves to the live (later) binding, by its own id.
    refs = [e for e in result.edges if e.edge_type == "references" and ":x" in e.dst]
    assert [e.dst for e in refs] == [x2.id]


def test_python_bindings_on_two_lines_are_unchanged(tmp_path: Path) -> None:
    one = analyze_python(_write(tmp_path / "one", "p.py", _PY))
    apart = analyze_python(_write(tmp_path / "apart", "p.py", _PY_APART))
    xs = [s for s in apart.symbols if s.name == "x"]
    assert [s.id.rsplit(":", 3)[1:] for s in xs] == [["3-3", "x", "variable"], ["4-4", "x", "variable"]]
    ys = [s for s in apart.symbols if s.name == "A.y"]
    assert [s.id.rsplit(":", 2)[1] for s in ys] == ["A.y", "A.y"]
    # Same declarations, one line or two: the same stable ids, in order.
    for name in ("x", "_", "A.y"):
        assert [s.stable_id for s in one.symbols if s.name == name] == [
            s.stable_id for s in apart.symbols if s.name == name
        ]


# (analyzer module, analyzer function, file, one-line source, the same
# declarations on lines of their own, pairs). A pair is (name, kind, line,
# the short names the first twin calls, the short names the later one calls).
_CASES = [
    ("java", "analyze_java", "A.java",
     "class A { void a(){} void b(){}\n"
     " /** doc */ void m(){ a(); } void m(int x){ b(); } A(){ a(); } A(int x){ b(); } }\n",
     "class A { void a(){} void b(){}\n"
     " /** doc */ void m(){ a(); }\n void m(int x){ b(); }\n A(){ a(); }\n A(int x){ b(); } }\n",
     [("A.m", "method", 2, {"A.a"}, {"A.b"}),
      ("A.A", "constructor", 2, {"A.a"}, {"A.b"})]),
    ("kotlin", "analyze_kotlin", "a.kt",
     "fun a() {}\nfun b() {}\n"
     "class A { fun m() { a() }; fun m(x: Int) { b() } }\n"
     "fun f() { a() }; fun f(x: Int) { b() }\n",
     "fun a() {}\nfun b() {}\n"
     "class A { fun m() { a() }\n fun m(x: Int) { b() } }\n"
     "fun f() { a() }\nfun f(x: Int) { b() }\n",
     [("A.m", "method", 3, {"a"}, {"b"}),
      ("f", "function", 4, {"a"}, {"b"})]),
    ("scala", "analyze_scala", "a.scala",
     "object O { def a() = 1; def b() = 2\n def f() = a(); def f(x: Int) = b() }\n",
     "object O { def a() = 1; def b() = 2\n def f() = a()\n def f(x: Int) = b() }\n",
     [("O.f", "method", 2, {"O.a"}, {"O.b"})]),
    ("groovy", "analyze_groovy", "a.groovy",
     "def a() {}\ndef b() {}\n"
     "def f() { a() }; def f(x) { b() }\n"
     "class G { def m() { a() }; def m(x) { b() } }\n",
     "def a() {}\ndef b() {}\n"
     "def f() { a() }\ndef f(x) { b() }\n"
     "class G { def m() { a() }\n def m(x) { b() } }\n",
     [("f", "function", 3, {"a"}, {"b"}),
      ("G.m", "method", 4, {"a"}, {"b"})]),
    ("csharp", "analyze_csharp", "a.cs",
     "class A { void a(){} void b(){}\n"
     " /// doc\n void M(){ a(); } void M(int x){ b(); } A(){ a(); } A(int x){ b(); } }\n",
     "class A { void a(){} void b(){}\n"
     " /// doc\n void M(){ a(); }\n void M(int x){ b(); }\n A(){ a(); }\n A(int x){ b(); } }\n",
     [("A.M", "method", 3, {"A.a"}, {"A.b"}),
      ("A.A", "constructor", 3, {"A.a"}, {"A.b"})]),
    ("c", "analyze_c", "a.c",
     "static void f(void); static void f(void);\n",
     "static void f(void);\nstatic void f(void);\n",
     [("f", "function", 1, set(), set())]),
    ("cpp", "analyze_cpp", "a.cpp",
     "void a() {}\nvoid b() {}\n"
     "void f(int) { a(); } void f(double) { b(); }\n"
     "struct S { void m() { a(); } void m(int) { b(); } S() { a(); } S(int) { b(); } };\n"
     "struct V { virtual void p() = 0; virtual void p(int) = 0; };\n",
     "void a() {}\nvoid b() {}\n"
     "void f(int) { a(); }\nvoid f(double) { b(); }\n"
     "struct S { void m() { a(); }\n void m(int) { b(); }\n S() { a(); }\n S(int) { b(); } };\n"
     "struct V { virtual void p() = 0;\n virtual void p(int) = 0; };\n",
     [("f", "function", 3, {"a"}, {"b"}),
      ("S::m", "method", 4, {"a"}, {"b"}),
      ("S::S", "method", 4, {"a"}, {"b"}),
      ("V::p", "method", 5, set(), set())]),
    # Redefinition on one line: legal, the later one wins at run time; each is
    # still a declaration with its own body.
    ("ruby", "analyze_ruby", "a.rb",
     "def a; end\ndef b; end\ndef f; a; end; def f; b; end\n"
     "class K; def m; a; end; def m; b; end; end\n",
     "def a; end\ndef b; end\ndef f; a; end\ndef f; b; end\n"
     "class K; def m; a; end\ndef m; b; end; end\n",
     [("f", "method", 3, {"a"}, {"b"}),
      ("K#m", "method", 4, {"a"}, {"b"})]),
    ("lua", "analyze_lua", "a.lua",
     "function a() end\nfunction b() end\n"
     "function f() a() end function f() b() end\n"
     "local function g() a() end local function g() b() end\n",
     "function a() end\nfunction b() end\n"
     "function f() a() end\nfunction f() b() end\n"
     "local function g() a() end\nlocal function g() b() end\n",
     [("f", "function", 3, {"a"}, {"b"}),
      ("g", "function", 4, {"a"}, {"b"})]),
    ("perl", "analyze_perl", "a.pl",
     "sub a {}\nsub b {}\nsub f { a(); } sub f { b(); }\n",
     "sub a {}\nsub b {}\nsub f { a(); }\nsub f { b(); }\n",
     [("f", "function", 3, {"a"}, {"b"})]),
    ("bash", "analyze_bash", "a.sh",
     "a() { :; }\nb() { :; }\nf() { a; }; f() { b; }\n",
     "a() { :; }\nb() { :; }\nf() { a; }\nf() { b; }\n",
     [("f", "function", 3, {"a"}, {"b"})]),
    ("powershell", "analyze_powershell", "a.ps1",
     "function a { }\nfunction b { }\nfunction f { a }; function f { b }\n",
     "function a { }\nfunction b { }\nfunction f { a }\nfunction f { b }\n",
     [("f", "function", 3, {"a"}, {"b"})]),
    ("php", "analyze_php", "a.php",
     "<?php\nfunction a(){}\nfunction b(){}\n"
     "if (1) { function f(){ a(); } } else { function f(){ b(); } }\n",
     "<?php\nfunction a(){}\nfunction b(){}\n"
     "if (1) { function f(){ a(); } }\nelse { function f(){ b(); } }\n",
     [("f", "function", 4, {"a"}, {"b"})]),
    ("go", "analyze_go", "a.go",
     "package a\nfunc a() {}\nfunc b() {}\nfunc init() { a() }; func init() { b() }\n",
     "package a\nfunc a() {}\nfunc b() {}\nfunc init() { a() }\nfunc init() { b() }\n",
     [("init", "function", 4, {"a"}, {"b"})]),
    ("rust", "analyze_rust", "a.rs",
     "fn a() {}\nfn b() {}\n#[cfg(x)] fn f() { a() } #[cfg(not(x))] fn f() { b() }\n",
     "fn a() {}\nfn b() {}\n#[cfg(x)] fn f() { a() }\n#[cfg(not(x))] fn f() { b() }\n",
     [("f", "function", 3, {"a"}, {"b"})]),
    ("sql", "analyze_sql_files", "a.sql",
     "CREATE TABLE t(a int); CREATE TABLE t(a int);\n",
     "CREATE TABLE t(a int);\nCREATE TABLE t(a int);\n",
     [("t", "table", 1, set(), set())]),
]


def _run(module: str, function: str, root: Path):
    import importlib

    mod = importlib.import_module(f"hypergumbo_lang_mainstream.{module}")
    return getattr(mod, function)(root)


def _in_order(result, name: str, kind: str):
    return sorted((s for s in result.symbols if s.name == name and s.kind == kind),
                  key=lambda s: (s.span.start_line, s.span.start_col))


def _calls_from(result, src: str) -> set[str]:
    return {e.dst.rsplit(":", 2)[1] for e in result.edges
            if e.edge_type == "calls" and e.src == src}


def _facts(result, name: str, kind: str):
    """(stable id, shape id, docstring) of each ``name`` / ``kind``, in source order."""
    return [(s.stable_id, s.shape_id, s.docstring)
            for s in sorted((s for s in result.symbols if s.name == name and s.kind == kind),
                            key=lambda s: (s.span.start_line, s.span.start_col))]


@pytest.mark.parametrize("case", _CASES, ids=[c[0] for c in _CASES])
def test_same_line_twins_get_two_ids_and_their_own_edges(case, tmp_path: Path) -> None:
    module, function, name, text, _apart, pairs = case
    result = _run(module, function, _write(tmp_path / "r", name, text))
    for sym_name, kind, line, first_calls, twin_calls in pairs:
        first, twin = _pair(result.symbols, sym_name, kind, line)
        assert _calls_from(result, first.id) == first_calls, sym_name
        assert _calls_from(result, twin.id) == twin_calls, sym_name
    ids = [s.id for s in result.symbols]
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize("case", _CASES, ids=[c[0] for c in _CASES])
def test_declarations_on_two_lines_are_unchanged(case, tmp_path: Path) -> None:
    """Control: on lines of their own the ids stay plain. Both forms give the
    same stable ids, shape ids and docstrings, in order: a twin's first holder
    loses neither its node (``node_for_symbol``) nor its stable id."""
    module, function, name, text, apart, pairs = case
    one = _run(module, function, _write(tmp_path / "one", name, text))
    two = _run(module, function, _write(tmp_path / "two", name, apart))
    for sym_name, kind, _line, _f, _t in pairs:
        assert len(_facts(two, sym_name, kind)) == 2  # reach
        assert _facts(one, sym_name, kind) == _facts(two, sym_name, kind), sym_name
        assert all("@" not in s.id for s in two.symbols if s.name == sym_name)


# (analyzer module, function, file, one-line source, the same source with each
# later twin moved to a line of its own, the (name, kind, line) of each pair).
# Each pair is the only two symbols of its name and kind in the file, so the
# separate-lines control gives each twin's own calls, stable id, shape id and
# docstring: the one-line twins must match it, in order.
_CONTROLLED = [
    ('objc', 'analyze_objc', 'a.mm',
     '@implementation A\n- (void)a { }\n- (void)b { }\n- (void)m { [self a]; } - (void)m { [self b]; }\n@end\n',
     '@implementation A\n- (void)a { }\n- (void)b { }\n- (void)m { [self a]; }\n- (void)m { [self b]; }\n@end\n',
     [('A.m', 'method', 4)]),
    ('cmake', 'analyze_cmake_files', 'CMakeLists.txt',
     'function(a) endfunction()\nfunction(b) endfunction()\nfunction(f) a() endfunction() function(f) b() endfunction()\nmacro(m) endmacro() macro(m) endmacro()\n',
     'function(a) endfunction()\nfunction(b) endfunction()\nfunction(f) a() endfunction()\nfunction(f) b() endfunction()\nmacro(m) endmacro()\nmacro(m) endmacro()\n',
     [('f', 'function', 3), ('m', 'macro', 4)]),
]


@pytest.mark.parametrize("case", _CONTROLLED, ids=[c[0] for c in _CONTROLLED])
def test_same_line_twins_match_their_separate_line_control(case, tmp_path: Path) -> None:
    module, function, name, text, apart, pairs = case
    one = _run(module, function, _write(tmp_path / "one", name, text))
    two = _run(module, function, _write(tmp_path / "two", name, apart))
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
