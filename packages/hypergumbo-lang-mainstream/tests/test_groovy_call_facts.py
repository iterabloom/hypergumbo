# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/groovy.py
"""What the Groovy analyzer binds itself, and what it hands the shared pass (ADR-0064).

The analyzer binds a call only on evidence Groovy itself uses and that it has
in its own file: the method of the type around the call, found by the call's
position, or a script's own ``def`` (``own_type``). Every other call is
emitted unresolved with the facts the ``inherited_calls`` linker reads, and
the linker decides through the caller's file's import table
(``AnalysisResult.import_scopes``) and the caller's package which declaration
a name means:

* ``receiver_type_hint``: the type a variable's declaration writes, or the
  one ``def x = new T()`` constructs;
* ``qualifier``: a receiver that names a type (``Util.helper()``,
  ``util.Util.helper()``), as written;
* ``enclosing_class``: a bare call the type does not declare; a ``super.``
  call, always, with ``super_receiver``;
* a construction (``new T()``) is an unresolved ``instantiates`` stub whose
  callee is the type as written.

The first half pins what the analyzer emits, route by route. The second half
runs the whole pipeline, each case with a namesake in another package, so
that a bind by name would show as wrong or as tied.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.ir import Edge
from hypergumbo_lang_mainstream.groovy import analyze_groovy


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _calls(tmp_path: Path, files: dict[str, str], edge_type: str = "calls") -> list[tuple[str, Edge]]:
    """(caller name, edge) of every edge of ``edge_type``; a file caller is
    named ``<file>``."""
    result = analyze_groovy(_write(tmp_path, files))
    names = {s.id: s.name for s in result.symbols}
    return [
        (names.get(e.src, "<file>"), e) for e in result.edges if e.edge_type == edge_type
    ]


def _callee(edge: Edge) -> str:
    return str((edge.meta or {}).get("callee_name") or edge.dst.split(":")[-2])


def _facts(edge: Edge) -> dict[str, Any]:
    meta = edge.meta or {}
    return {k: meta[k] for k in ("receiver_type_hint", "qualifier", "enclosing_class",
                                 "super_receiver", "call_construct", "argument_count")
            if k in meta}


def _stub(calls: list[tuple[str, Edge]], callee: str) -> dict[str, Any]:
    found = [e for _, e in calls if _callee(e) == callee]
    assert len(found) == 1, (callee, [(_callee(e), e.meta) for _, e in calls])
    assert not found[0].is_resolved, found[0].dst
    return _facts(found[0])


# --------------------------------------------------------------- the table


def test_every_file_hands_over_its_import_table(tmp_path: Path) -> None:
    """Single-type, aliased, star, static and static-star imports, keyed by
    the file's path as its symbols spell it; the file's package is the
    table's own namespace. A file with no import hands over an empty table."""
    result = analyze_groovy(_write(tmp_path, {
        "app/A.groovy": (
            "package app.web\n"
            "import data.Conn\n"
            "import data.Pool as P\n"
            "import util.*\n"
            "import static util.Strings.trim\n"
            "import static util.Strings.pad as padLeft\n"
            "import static util.Numbers.*\n"
            "import Lonely\n"
            "class A {}\n"
        ),
        "B.groovy": "class B {}\n",
    }))
    paths = {s.name: s.path for s in result.symbols}
    a, b = result.import_scopes[paths["A"]], result.import_scopes[paths["B"]]
    assert a.own_namespace == "app.web" and b.own_namespace == ""
    assert (a.named("Conn").module, a.named("Conn").name) == ("data", "Conn")
    assert (a.named("P").module, a.named("P").name) == ("data", "Pool")
    assert (a.named("trim").module, a.named("trim").name) == ("util.Strings", "trim")
    assert (a.named("padLeft").module, a.named("padLeft").name) == ("util.Strings", "pad")
    assert a.wildcard_modules == ("util", "util.Numbers")
    # ``import Lonely``: a type of the unnamed package, no module to bind it in.
    assert a.named("Lonely") is None
    assert b.wildcard_modules == () and b.named("B") is None
    # The name step is not for Groovy: it has no screen of its library's names.
    assert not a.library_names_screened and not b.library_names_screened


# ------------------------------------------------------- the declared names


def test_every_method_and_function_carries_its_declared_name(tmp_path: Path) -> None:
    """``package.Outer.Inner.m``; a ``def`` or a method outside every type
    is a member of the class its script compiles to, named after the file.
    ``Symbol.name`` keeps its old value: it is a stable-id input."""
    result = analyze_groovy(_write(tmp_path, {
        "p/Outer.groovy": (
            "package a.b\n"
            "class Outer {\n"
            "    class Inner { void go() {} }\n"
            "    void m() {}\n"
            "}\n"
        ),
        "p/build.gradle": "def task1() {}\nvoid task2() {}\n",
        "p/my.tool.groovy": "package t\ndef run() {}\n",
        "p/I.groovy": "package i\ninterface I {\n    default m(String s) { s }\n}\n",
    }))
    qualified = {(s.kind, s.name): s.qualified_name for s in result.symbols}
    assert qualified[("method", "Inner.go")] == "a.b.Outer.Inner.go"
    assert qualified[("method", "Outer.m")] == "a.b.Outer.m"
    assert qualified[("class", "Inner")] == "a.b.Outer.Inner"
    assert qualified[("function", "task1")] == "build.task1"
    assert qualified[("method", "task2")] == "build.task2"
    assert qualified[("function", "run")] == "t.my_tool.run"
    # ``default m(..)``: the grammar reads a method with no name; its declared
    # name is not its interface's.
    assert qualified[("method", "I.")] == "i.I."


def test_every_callable_declares_its_parameters_when_the_grammar_read_them(tmp_path: Path) -> None:
    """A default value, a varargs parameter and a last parameter of an array
    type (which Groovy calls with any number of arguments). An untyped
    parameter does not parse in this grammar: no key, the arity unknown."""
    result = analyze_groovy(_write(tmp_path, {"A.groovy": (
        "class A {\n"
        "    void a(int x, String s = 'y') {}\n"
        "    void b(String f, Object... rest) {}\n"
        "    void c(String[] all) {}\n"
        "    void d() {}\n"
        "    def e(x) {}\n"
        "}\n"
        "def top(int n) {}\n"
    )}))
    params = {s.name: (s.meta or {}).get("parameters") for s in result.symbols}
    assert params["A.a"] == [
        {"name": "x", "type": "int", "default": False},
        {"name": "s", "type": "String", "default": True},
    ]
    assert params["A.b"][1] == {"name": "rest", "type": "Object", "default": False, "variadic": True}
    assert params["A.c"] == [{"name": "all", "type": "String[]", "default": False, "variadic": True}]
    assert params["A.d"] == []
    assert params["A.e"] is None
    assert params["top"] == [{"name": "n", "type": "int", "default": False}]


# ------------------------------------------- what the analyzer binds itself


def test_a_bare_call_binds_the_member_of_the_type_around_it(tmp_path: Path) -> None:
    """The nested type's own ``m`` for a call in the nested type, the outer
    type's for a call in the outer one; ``this.m()`` likewise. Of two
    overloads, the one that takes the arguments written."""
    calls = _calls(tmp_path, {"A.groovy": (
        "class Outer {\n"
        "    int m() { return 1 }\n"
        "    int m(int a, int b) { return 2 }\n"
        "    int go() { return m() + this.m(1, 2) }\n"
        "    class Inner {\n"
        "        int m() { return 3 }\n"
        "        int go() { return m() }\n"
        "    }\n"
        "}\n"
        "class Other { int m() { return 4 } }\n"
    )})
    result = analyze_groovy(tmp_path)
    line_of = {s.id: s.span.start_line for s in result.symbols if s.span}
    resolved = sorted(
        (caller, e.line, line_of[e.dst], e.resolved_by)  # type: ignore[index]
        for caller, e in calls if e.is_resolved
    )
    assert resolved == [
        ("Inner.go", 7, 6, "own_type"),
        ("Outer.go", 4, 2, "own_type"),
        ("Outer.go", 4, 3, "own_type"),
    ]


def test_a_member_the_type_does_not_declare_goes_to_the_hierarchy_walk(tmp_path: Path) -> None:
    """A bare call the type does not declare, an own member that cannot take
    the call, and ``super.m()`` (never the type's own ``m``)."""
    calls = _calls(tmp_path, {"A.groovy": (
        "class A extends Base {\n"
        "    void m() {}\n"
        "    void go() {\n"
        "        inherited(1)\n"
        "        m(1, 2)\n"
        "        super.m()\n"
        "    }\n"
        "}\n"
    )})
    assert _stub(calls, "inherited") == {
        "enclosing_class": "A", "call_construct": "function", "argument_count": 1,
    }
    assert [_facts(e) for _, e in calls if _callee(e) == "m"] == [
        {"enclosing_class": "A", "call_construct": "function", "argument_count": 2},
        {"enclosing_class": "A", "super_receiver": True, "call_construct": "method",
         "argument_count": 0},
    ]


def test_a_script_calls_its_own_functions(tmp_path: Path) -> None:
    """A script's ``def`` functions are methods of its class: a call at the
    top of the script (the file is the caller) and a call in one of them are
    bound to the script's own; a function another script declares is not."""
    calls = _calls(tmp_path, {
        "build.gradle": "def helper() {}\nhelper()\ntask('x') { helper() }\ndef go() { helper() }\n",
        "other.gradle": "def elsewhere() {}\n",
        "Main.groovy": "class Main { void run() { elsewhere() } }\n",
    })
    bound = sorted((caller, e.line) for caller, e in calls if e.is_resolved)
    assert bound == [("<file>", 2), ("<file>", 3), ("go", 4)]
    assert all(e.resolved_by == "own_type" for _, e in calls if e.is_resolved)  # type: ignore[index]
    assert _stub(calls, "elsewhere")["enclosing_class"] == "Main"
    assert _stub(calls, "task") == {"call_construct": "function", "argument_count": 2}


# ------------------------------------------------------------ what it reports


def test_a_receiver_whose_declaration_writes_a_type(tmp_path: Path) -> None:
    """A parameter, a local, a field, ``def x = new T()``, a ``for`` and a
    ``catch`` variable, a typed closure parameter (which the grammar reads as
    a call ``Item i``: no stub for it), and ``new T().m()``: the type as
    written. ``def`` and an untyped closure parameter type nothing."""
    calls = _calls(tmp_path, {"A.groovy": (
        "class A {\n"
        "    Store field\n"
        "    void go(Conn c, List<Row> rows, def d) {\n"
        "        Pool p = make()\n"
        "        def q = new a.b.Queue<Row>()\n"
        "        c.p1()\n"
        "        rows.p2()\n"
        "        d.p3()\n"
        "        p.p4()\n"
        "        q.p5()\n"
        "        field.p6()\n"
        "        for (Item it2 : rows) { it2.p7() }\n"
        "        try { } catch (IOException e) { e.p8() }\n"
        "        rows.each { Row r -> r.p9() }\n"
        "        rows.each { x -> x.p10() }\n"
        "        rows.each { it.p11() }\n"
        "        rows.each { Conn c, Row r -> c.p13() }\n"
        "        rows.each { Conn c, x -> x.p14() }\n"
        "        new Store().p12()\n"
        "    }\n"
        "}\n"
    )})
    hints = {_callee(e): (e.meta or {}).get("receiver_type_hint") for _, e in calls}
    assert hints == {
        "make": None, "each": "List<Row>",
        "p1": "Conn", "p2": "List<Row>", "p3": None, "p4": "Pool", "p5": "a.b.Queue<Row>",
        "p6": "Store", "p7": "Item", "p8": "IOException", "p9": "Row", "p10": None,
        "p11": None, "p12": "Store", "p13": "Conn", "p14": None,
    }
    assert _stub(calls, "p3") == {"call_construct": "method", "argument_count": 0}


def test_a_receiver_that_names_a_type_is_the_qualifier_as_written(tmp_path: Path) -> None:
    """``Util.m()`` and ``a.b.Util.m()``; a variable spelled like a type is
    the variable; a lower-case name nothing declares (a property) is no
    qualifier; an import alias names the module the callee lives in."""
    calls = _calls(tmp_path, {"A.groovy": (
        "import data.Pool as P\n"
        "class A {\n"
        "    void go(Conn Util) {\n"
        "        Helper.q1(1)\n"
        "        a.b.Helper.q2()\n"
        "        Util.q3()\n"
        "        executer.q4()\n"
        "        P.q5()\n"
        "        a.b.c.q6()\n"
        "        get().q7()\n"
        "        a?.q8()\n"
        "        this.Helper.q9()\n"
        "        xs[0].Helper.q10()\n"
        "        this.q11()\n"
        "    }\n"
        "}\n"
    )})
    assert _stub(calls, "q1") == {"qualifier": "Helper", "call_construct": "function", "argument_count": 1}
    assert _stub(calls, "q2")["qualifier"] == "a.b.Helper"
    assert _stub(calls, "q3") == {"receiver_type_hint": "Conn", "call_construct": "method", "argument_count": 0}
    assert _stub(calls, "q4") == {"call_construct": "method", "argument_count": 0}
    q5 = next(e for _, e in calls if _callee(e) == "q5")
    assert q5.meta["qualifier"] == "P" and q5.dst_ref is not None  # type: ignore[index]
    assert q5.dst_ref.module_path == "data.Pool"
    assert _stub(calls, "q6") == {"call_construct": "method", "argument_count": 0}
    assert _stub(calls, "q7") == {"call_construct": "method", "argument_count": 0}
    # ``a?.q8()``: the grammar loses the receiver; never a bare call of A's own.
    assert _stub(calls, "q8") == {"call_construct": "method", "argument_count": 0}
    # A property of ``this`` or of an expression is no type's name.
    assert _stub(calls, "q9") == {"call_construct": "method", "argument_count": 0}
    assert _stub(calls, "q10") == {"call_construct": "method", "argument_count": 0}
    # ``this.q11()`` that ``A`` does not declare: the hierarchy walk, as a
    # call on a receiver (no function or imported member is looked for).
    assert _stub(calls, "q11") == {"enclosing_class": "A", "call_construct": "method", "argument_count": 0}


def test_a_call_named_by_a_reserved_word_makes_no_stub(tmp_path: Path) -> None:
    """``goto(1)`` parses as a call of ``goto``; a reserved word names no
    method, so no stub is made. Control: ``foo(1)`` is a call."""
    calls = _calls(tmp_path, {"A.groovy": "class A {\n  void m() {\n    goto(1)\n    foo(1)\n  }\n}\n"})
    assert sorted(_callee(e) for _, e in calls) == ["foo"]


def test_a_safe_navigation_call_alone_keeps_its_receiver(tmp_path: Path) -> None:
    """``a?.q()`` as the only statement: the grammar leaves ``q()`` after an
    error node that holds the ``.``; it is a call on a receiver, never a bare
    call of the type's own ``q``."""
    calls = _calls(tmp_path, {"A.groovy": (
        "class A {\n"
        "    void q() {}\n"
        "    void go() {\n"
        "        a?.q()\n"
        "    }\n"
        "}\n"
    )})
    assert _stub(calls, "q") == {"call_construct": "method", "argument_count": 0}


def test_a_construction_is_reported_with_the_type_as_written(tmp_path: Path) -> None:
    calls = _calls(tmp_path, {"A.groovy": (
        "class A {\n"
        "    void go() {\n"
        "        new Conn(1, 2)\n"
        "        new a.b.Pool<Row>()\n"
        "    }\n"
        "}\n"
    )}, edge_type="instantiates")
    assert sorted((_callee(e), _facts(e)["argument_count"], e.is_resolved) for _, e in calls) == [
        ("Conn", 2, False), ("a.b.Pool", 0, False),
    ]


def test_a_call_in_no_method_has_the_type_or_the_file_for_caller(tmp_path: Path) -> None:
    """A field initialiser, a constructor body and a Spock feature method
    named by a string (the grammar's constructor with an error in its name):
    the class around it, by position. A script's top level: the file."""
    calls = _calls(tmp_path, {"A.groovy": (
        "class A {\n"
        "    def f = compute()\n"
        "    A() { init() }\n"
        "    def \"it works\"() {\n"
        "        given:\n"
        "        prepare()\n"
        "    }\n"
        "}\n"
        "println 'x'\n"
    )})
    callers = {_callee(e): caller for caller, e in calls}
    assert callers["compute"] == "A"
    assert callers["prepare"] == "A"
    assert callers["println"] == "<file>"


def test_what_the_grammar_reads_as_a_call_and_is_none(tmp_path: Path) -> None:
    """``trait T extends B {`` was the call ``trait T`` and ``extends`` (a
    reserved word names no method, and no stub was made); the trait now
    parses as one (WI-fanup), its method the caller of its call."""
    calls = _calls(tmp_path, {"T.groovy": "trait T extends B {\n    void x() { y() }\n}\n"})
    assert not {"trait", "extends"} & {_callee(e) for _, e in calls}
    assert [(caller, _callee(e)) for caller, e in calls] == [("T.x", "y")]


def test_how_many_arguments_a_call_writes(tmp_path: Path) -> None:
    """Named arguments are one ``Map``; a trailing closure is one more; a
    spread says nothing."""
    calls = _calls(tmp_path, {"A.groovy": (
        "class A {\n"
        "    void go(List xs) {\n"
        "        a1(x: 1, y: 2) { it }\n"
        "        a2(1, 2, 3)\n"
        "        a3 { }\n"
        "        a4(*xs)\n"
        "    }\n"
        "}\n"
    )})
    counts = {_callee(e): (e.meta or {}).get("argument_count") for _, e in calls}
    assert counts == {"a1": 2, "a2": 3, "a3": 1, "a4": None}


# --------------------------------------------- the whole pipeline, end to end


def _map(tmp_path: Path, files: dict[str, str]) -> dict[str, Any]:
    repo = _write(tmp_path / "repo", files)
    out = tmp_path / "map.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    return json.loads(out.read_text())


def _resolved(
    data: dict[str, Any], caller: str, callee: str, edge_type: str = "calls",
) -> list[tuple[str, str]]:
    """(target's qualified name, mark) of each resolved edge of ``edge_type``
    from ``caller`` to a symbol named ``callee`` (a method by its last
    segment, a type by its name)."""
    nodes = {n["id"]: n for n in data["nodes"]}
    return sorted(
        (nodes[e["dst"]].get("qualified_name") or "", (e.get("meta") or {}).get("resolved_by"))
        for e in data["edges"]
        if e["type"] == edge_type and e.get("is_resolved")
        and not (e.get("meta") or {}).get("superseded_by")
        and nodes.get(e["src"], {}).get("name") == caller
        and e["dst"] in nodes
        and (nodes[e["dst"]]["name"] == callee or nodes[e["dst"]]["name"].endswith("." + callee))
    )


def _util(package: str) -> str:
    return (
        f"package {package}\n"
        "class Util {\n"
        "    static int helper() { return 1 }\n"
        "    void open() {}\n"
        "}\n"
    )


_NAMESAKES = {"util/Util.groovy": _util("util"), "decoy/Util.groovy": _util("decoy")}


def test_end_to_end_a_statically_imported_method_through_the_import(tmp_path: Path) -> None:
    data = _map(tmp_path, {**_NAMESAKES, "app/Main.groovy": (
        "package app\nimport static util.Util.helper\n"
        "class Main { void run() { helper() } }\n"
    )})
    assert _resolved(data, "Main.run", "helper") == [("util.Util.helper", "import")]


def test_end_to_end_a_qualified_call_reaches_the_type_it_names(tmp_path: Path) -> None:
    data = _map(tmp_path, {**_NAMESAKES, "app/Main.groovy": (
        "package app\nimport util.Util\n"
        "class Main {\n"
        "    void run() { Util.helper() }\n"
        "    void full() { decoy.Util.helper() }\n"
        "}\n"
    )})
    assert _resolved(data, "Main.run", "helper") == [("util.Util.helper", "qualified")]
    assert _resolved(data, "Main.full", "helper") == [("decoy.Util.helper", "qualified")]


def test_end_to_end_a_typed_receiver_reaches_the_imported_class_not_a_namesake(tmp_path: Path) -> None:
    data = _map(tmp_path, {**_NAMESAKES, "app/Main.groovy": (
        "package app\nimport decoy.Util\n"
        "class Main { void run(Util u) { u.open() } }\n"
    )})
    assert _resolved(data, "Main.run", "open") == [("decoy.Util.open", "receiver_type")]


def test_end_to_end_the_callers_own_package(tmp_path: Path) -> None:
    """A type of the caller's package needs no import; the namesake in
    another package is not it. ``new`` is bound the same way."""
    data = _map(tmp_path, {**_NAMESAKES, "util/Main.groovy": (
        "package util\n"
        "class Main {\n"
        "    void run() { Util.helper() }\n"
        "    void make() { def u = new Util(); u.open() }\n"
        "}\n"
    )})
    assert _resolved(data, "Main.run", "helper") == [("util.Util.helper", "qualified")]
    assert _resolved(data, "Main.make", "Util", "instantiates") == [("util.Util", "same_module")]
    assert _resolved(data, "Main.make", "open") == [("util.Util.open", "receiver_type")]


def test_end_to_end_an_untyped_receiver_stays_unresolved(tmp_path: Path) -> None:
    """``open`` has holders in the tree; the receiver's type is not known,
    and the name step is off for Groovy."""
    data = _map(tmp_path, {**_NAMESAKES, "app/Main.groovy": (
        "package app\nclass Main { void run(def u) { u.open() } }\n"
    )})
    assert _resolved(data, "Main.run", "open") == []


def test_end_to_end_a_library_name_the_tree_also_declares(tmp_path: Path) -> None:
    """``String.trim`` and ``java.io.File`` (a default import): the tree's
    own ``trim`` and the ``File`` of a package the file does not import are
    not what the call means."""
    data = _map(tmp_path, {
        "text/Text.groovy": "package text\nclass Text { String trim() { return '' } }\n",
        "io/File.groovy": "package io\nclass File { File(String p) {} }\n",
        "app/Main.groovy": (
            "package app\n"
            "class Main {\n"
            "    void run(String s) { s.trim() }\n"
            "    void file() { new File('x') }\n"
            "}\n"
        ),
    })
    assert _resolved(data, "Main.run", "trim") == []
    assert _resolved(data, "Main.file", "File", "instantiates") == []


def test_end_to_end_super_reaches_the_parent_not_the_override(tmp_path: Path) -> None:
    data = _map(tmp_path, {
        "app/Base.groovy": "package app\nclass Base { void m() {} }\n",
        "app/Kid.groovy": "package app\nclass Kid extends Base { void m() { super.m() } }\n",
    })
    assert _resolved(data, "Kid.m", "m") == [("app.Base.m", "own_type")]


def test_end_to_end_a_groovy_call_into_a_java_class_of_the_tree(tmp_path: Path) -> None:
    """The shared pass binds within one call language: a Groovy caller of a
    Java class of the same tree stays unresolved (before ADR-0064 too: the
    analyzer's own tables held Groovy symbols only)."""
    data = _map(tmp_path, {
        "src/main/java/j/Conn.java": "package j;\npublic class Conn { public void open() {} }\n",
        "src/test/groovy/j/ConnTest.groovy": (
            "package j\nclass ConnTest { void t(Conn c) { c.open(); new Conn() } }\n"
        ),
    })
    assert _resolved(data, "ConnTest.t", "open") == []
    assert _resolved(data, "ConnTest.t", "Conn", "instantiates") == []
