# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where an untyped receiver came from: the Kotlin stubs' ``receiver_origin``.

A call on a receiver the analyzer did not type states where the receiver
came from (ADR-0064, "Step 1 after the rollout"), for the shared pass to type it
from the declared return type of the call it came from: an inline call
(``f().g()``, ``f()?.g()``, ``f()!!.g()``, ``(f()).g()``), a local bound to
a call (``val x = f(); x.g()``, ``f()!!``, ``f() ?: return``), a property of
the file whose initializer is a call (``client.m()``, ``this.client.m()``),
or a literal (``builtin_value``). The producing call is stated exactly as its
own stub states it; that is pinned below as a property over every stub of a
fixture, not only on chosen cases.

What states no origin: a stub that names its receiver otherwise (a type, an
owner, ``super``), a cast, a call on a value nothing traced, and an origin
deeper than ``receiver_origin.DEPTH_CAP`` calls (a chain cut short would type
the wrong call).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from hypergumbo_core.ir import Edge
from hypergumbo_core.receiver_origin import DEPTH_CAP
from hypergumbo_lang_mainstream.kotlin import analyze_kotlin


def _stubs(tmp_path: Path, source: str, caller: str = "go") -> list[Edge]:
    (tmp_path / "A.kt").write_text(source)
    result = analyze_kotlin(tmp_path)
    src = next(s.id for s in result.symbols if s.name == caller)
    return [e for e in result.edges if e.edge_type == "calls" and e.src == src
            and not e.is_resolved]


def _origin(edges: list[Edge], callee: str, line: int | None = None) -> Any:
    """The ``receiver_origin`` of the one stub of ``callee`` (on ``line``);
    ``"-"`` where it states none."""
    found = [e for e in edges if (e.meta or {}).get("callee_name") == callee
             and (line is None or e.line == line)]
    assert len(found) == 1, (callee, line, [(e.line, e.meta) for e in edges])
    return (found[0].meta or {}).get("receiver_origin", "-")


def _call(callee: str, **facts: Any) -> dict[str, Any]:
    return {"kind": "call", "callee": callee, **facts}


_BUILTIN = {"kind": "builtin_value"}


def test_an_inline_call_receiver_states_the_call(tmp_path: Path) -> None:
    edges = _stubs(tmp_path, (
        "class A {\n    fun f(x: Int): B = B()\n}\n"
        "class B\n"
        "fun make(): A = A()\n"
        "fun go(a: A) {\n"
        "    make().g()\n"           # 7
        "    a.f(1).g()\n"           # 8
        "    make()?.g()\n"          # 9
        "    make()!!.g()\n"         # 10
        "    (make()).g()\n"         # 11
        "    make(1) { }.g()\n"      # 12
        "    a.g()\n"                # 13
        "}\n"
    ))
    made = _call("make", argument_count=0)
    assert _origin(edges, "g", 7) == made
    assert _origin(edges, "g", 8) == _call(
        "f", argument_count=1, receiver_type_hint="A", call_construct="method")
    assert _origin(edges, "g", 9) == made
    assert _origin(edges, "g", 10) == made
    assert _origin(edges, "g", 11) == made
    # A trailing lambda is one more argument of the call it follows.
    assert _origin(edges, "g", 12) == _call("make", argument_count=2)
    # Control: a typed receiver is stated by its type, never by an origin.
    assert _origin(edges, "g", 13) == "-"
    assert next(e for e in edges if e.line == 13).meta["receiver_type_hint"] == "A"


def _links(count: int) -> str:
    """``a.m1().m2()...`` of ``count`` calls on the typed ``a``."""
    return "a" + "".join(f".m{n}()" for n in range(1, count + 1))


def test_a_chain_states_each_link_and_a_chain_too_deep_states_none(tmp_path: Path) -> None:
    edges = _stubs(tmp_path, (
        "fun go(a: A) {\n"
        "    make().b().c()\n"                    # 2
        f"    {_links(DEPTH_CAP + 1)}\n"          # 3: the last link's origin is DEPTH_CAP calls
        f"    {_links(DEPTH_CAP + 2)}\n"          # 4: the last link's would be one more
        "}\n"
    ))
    assert _origin(edges, "c", 2) == _call(
        "b", argument_count=0, call_construct="method",
        receiver=_call("make", argument_count=0))
    deepest = _origin(edges, f"m{DEPTH_CAP + 1}", 3)
    assert deepest["callee"] == f"m{DEPTH_CAP}"
    innermost = deepest
    for _ in range(DEPTH_CAP - 1):
        innermost = innermost["receiver"]
    assert innermost == _call(
        "m1", argument_count=0, receiver_type_hint="A", call_construct="method")
    assert _origin(edges, f"m{DEPTH_CAP + 2}", 4) == "-"
    # Every shorter link of the too-deep chain still states its own origin.
    assert _origin(edges, f"m{DEPTH_CAP + 1}", 4) == deepest


def test_a_local_bound_to_a_call_states_the_call(tmp_path: Path) -> None:
    edges = _stubs(tmp_path, (
        "fun go(a: A) {\n"
        "    val x = a.f()\n    x.g()\n"                       # 3
        "    val z = make()!!\n    z.g()\n"                    # 5
        "    val w = make() ?: return\n    w.g()\n"            # 7
        "    val v = (make())\n    v.g()\n"                    # 9
        "    val y = x.h(2)\n    y.g()\n"                      # 11
        "    val d = make() ?: other()\n    d.g()\n"           # 13
        "    val c = make() as A\n    c.g()\n"                 # 15
        "    val s = \"text\"\n    s.g()\n"                    # 17
        "}\n"
    ))
    at_x = _call("f", argument_count=0, receiver_type_hint="A", call_construct="method")
    made = _call("make", argument_count=0)
    assert _origin(edges, "g", 3) == at_x
    assert _origin(edges, "g", 5) == made
    assert _origin(edges, "g", 7) == made
    assert _origin(edges, "g", 9) == made
    # A local bound to a call on a local bound to a call: a chain.
    assert _origin(edges, "g", 11) == _call(
        "h", argument_count=1, call_construct="method", receiver=at_x)
    # An elvis with a fallback value and a cast are values of their own.
    assert _origin(edges, "g", 13) == "-"
    assert _origin(edges, "g", 15) == "-"
    assert _origin(edges, "g", 17) == _BUILTIN


def test_an_elvis_that_leaves_keeps_the_calls_value(tmp_path: Path) -> None:
    edges = _stubs(tmp_path, (
        "fun go(xs: List<Int>) {\n"
        "    for (i in xs) {\n"
        "        val a = make() ?: continue\n        a.g()\n"      # 4
        "        val b = make() ?: break\n        b.g()\n"         # 6
        "        val c = make() ?: throw E()\n        c.g()\n"     # 8
        "    }\n"
        "}\n"
    ))
    made = _call("make", argument_count=0)
    assert [_origin(edges, "g", line) for line in (4, 6, 8)] == [made, made, made]


def test_a_property_whose_initializer_is_a_call_states_the_call(tmp_path: Path) -> None:
    edges = _stubs(tmp_path, (
        "class CallTest {\n"
        "    val rule = Rule()\n"
        "    private var client = rule.newClient()\n"
        "    fun go() {\n"
        "        client.newCall(1)\n"          # 5
        "        this.client.newCall(2)\n"     # 6
        "    }\n"
        "}\n"
    ), caller="CallTest.go")
    state = _call("newClient", argument_count=0, receiver_type_hint="Rule",
                  call_construct="method")
    assert _origin(edges, "newCall", 5) == state
    assert _origin(edges, "newCall", 6) == state


def test_a_literal_receiver_is_a_builtin_value(tmp_path: Path) -> None:
    edges = _stubs(tmp_path, (
        "fun go() {\n"
        "    \"x\".g()\n    \"\"\"y\"\"\".g()\n    1.g()\n    1.5.g()\n    'c'.g()\n"
        "    true.g()\n    null.g()\n"
        "    \"x\".trim().g()\n"           # 9: a call on a literal's call
        "    xs[0].g()\n"                  # 10: an index: no origin
        "    val v = make()\n"
        "    v.Inner.g()\n"               # 12: a value's member, not a path of names
        "}\n"
    ))
    assert [_origin(edges, "g", line) for line in range(2, 9)] == [_BUILTIN] * 7
    assert _origin(edges, "g", 9) == _call(
        "trim", argument_count=0, call_construct="method", receiver=_BUILTIN)
    assert _origin(edges, "g", 10) == "-"
    assert _origin(edges, "g", 12) == "-"
    assert "qualifier" not in next(e for e in edges if e.line == 12).meta


def test_a_receiver_named_otherwise_or_untraced_states_no_origin(tmp_path: Path) -> None:
    edges = _stubs(tmp_path, (
        "class K {\n"
        "    fun mk(): K = K()\n"
        "    fun go(p: P) {\n"
        "        Foo().g()\n"              # 4: a construction types it
        "        Util.make().g()\n"        # 5: an owner's call
        "        super.make().g()\n"       # 6
        "        mk().g()\n"               # 7: the own member
        "        this.mk().g()\n"          # 8
        "        unknown.make().g()\n"     # 9: a call on a value nothing traced
        "        make().g()\n"             # 10: a bare call written in a type
        "        p.make().g()\n"           # 11
        "    }\n"
        "}\n"
    ), caller="K.go")
    assert _origin(edges, "g", 4) == "-"
    assert next(e for e in edges if e.line == 4 and e.meta["callee_name"] == "g").meta[
        "receiver_type_hint"] == "Foo"
    assert _origin(edges, "g", 5) == _call(
        "make", argument_count=0, qualifier="Util", call_construct="method")
    assert _origin(edges, "g", 6) == _call(
        "make", argument_count=0, enclosing_class="K", super_receiver=True,
        call_construct="method")
    # The own member is stated as the stub of a bare call in ``K`` is.
    assert _origin(edges, "g", 7) == _call("mk", argument_count=0, enclosing_class="K")
    assert _origin(edges, "g", 8) == _call(
        "mk", argument_count=0, enclosing_class="K", call_construct="method")
    assert _origin(edges, "g", 9) == "-"
    assert _origin(edges, "g", 10) == _call("make", argument_count=0, enclosing_class="K")
    assert _origin(edges, "g", 11) == _call(
        "make", argument_count=0, receiver_type_hint="P", call_construct="method")


def test_the_map_that_binds_a_name_hides_it_in_the_other(tmp_path: Path) -> None:
    """A local bound to a call is no longer the typed property of the same
    name, and a local typed is no longer the property whose origin is a
    call; each comes back when the function closes. A parameter and a class
    parameter are typed, never the origin of another class's property."""
    edges = _stubs(tmp_path, (
        "class Factory\n"
        "class T {\n"
        "    private val factory = Factory()\n"
        "    private val client = make()\n"
        "    fun a() {\n"
        "        val factory = make()\n        factory.g()\n"       # 7
        "        val client = Factory()\n        client.g()\n"      # 9
        "    }\n"
        "    fun b(client: Conn) {\n"
        "        factory.g()\n"                                     # 12
        "        client.g()\n"                                      # 13
        "    }\n"
        "    fun c() {\n"
        "        client.g()\n"                                      # 16
        "        this.client.g()\n"                                 # 17
        "        val client = other()\n"
        "        this.client.g()\n"                                 # 19
        "    }\n"
        "}\n"
        "class U(val client: Conn) {\n"
        "    fun d() {\n        client.g()\n    }\n"                # 24
        "}\n"
    ), caller="T.a")
    made = _call("make", argument_count=0, enclosing_class="T")
    assert _origin(edges, "g", 7) == made
    assert "receiver_type_hint" not in next(e for e in edges if e.line == 7).meta
    assert _origin(edges, "g", 9) == "-"
    assert next(e for e in edges if e.line == 9).meta["receiver_type_hint"] == "Factory"
    result = analyze_kotlin(tmp_path)
    by_name = {s.name: s.id for s in result.symbols}

    def stub(caller: str, line: int) -> dict[str, Any]:
        return next(e.meta or {} for e in result.edges
                    if e.src == by_name[caller] and e.line == line and not e.is_resolved)

    assert stub("T.b", 12).get("receiver_type_hint") == "Factory"
    assert "receiver_origin" not in stub("T.b", 12)
    assert stub("T.b", 13).get("receiver_type_hint") == "Conn"
    assert "receiver_origin" not in stub("T.b", 13)
    assert stub("T.c", 16).get("receiver_origin") == made
    assert stub("T.c", 17).get("receiver_origin") == made
    # ``this.client`` is the property, never the local of the same name.
    assert "receiver_origin" not in stub("T.c", 19)
    assert stub("U.d", 24).get("receiver_type_hint") == "Conn"
    assert "receiver_origin" not in stub("U.d", 24)


def test_a_name_the_type_map_binds_or_a_parameter_takes_no_property_origin(
    tmp_path: Path,
) -> None:
    """Where the type map answers first, an origin left behind would show
    through a name bound to the local (``val alias = pool``), and a class
    parameter the type map does not type (``Conn?``) would read another
    class's property. Controls: the same names with nothing in between."""
    edges = _stubs(tmp_path, (
        "class T {\n"
        "    private val pool = make()\n"
        "    private val client = make()\n"
        "    fun go() {\n"
        "        val pool = Factory()\n"
        "        val alias = pool\n        alias.g()\n"          # 7
        "    }\n"
        "    fun control() {\n"
        "        val alias = pool\n        alias.g()\n"          # 11
        "        client.g()\n"                                    # 12
        "    }\n"
        "}\n"
        "class V(val client: Conn?) {\n"
        "    fun e() {\n        client.g()\n    }\n"            # 17
        "}\n"
    ), caller="T.go")
    assert _origin(edges, "g", 7) == "-"
    result = analyze_kotlin(tmp_path)
    by_name = {s.name: s.id for s in result.symbols}

    def stub(caller: str, line: int) -> dict[str, Any]:
        return next(e.meta or {} for e in result.edges
                    if e.src == by_name[caller] and e.line == line and not e.is_resolved)

    made = _call("make", argument_count=0, enclosing_class="T")
    assert stub("T.control", 11).get("receiver_origin") == made
    assert stub("T.control", 12).get("receiver_origin") == made
    assert "receiver_origin" not in stub("V.e", 17)


def test_a_local_bound_to_a_call_too_deep_hides_the_outer_type(tmp_path: Path) -> None:
    edges = _stubs(tmp_path, (
        "class T {\n"
        "    private val x = Factory()\n"
        "    fun go(a: A) {\n"
        f"        val x = {_links(DEPTH_CAP + 1)}\n        x.g()\n"   # 5
        "        val y = x.h()\n        y.g()\n"                      # 7
        "    }\n"
        "}\n"
    ), caller="T.go")
    stub = next(e for e in edges if e.line == 5 and e.meta["callee_name"] == "g")
    assert "receiver_origin" not in stub.meta and "receiver_type_hint" not in stub.meta
    # Control: the chain itself is stated, on its last link's stub.
    assert _origin(edges, f"m{DEPTH_CAP + 1}", 4)["callee"] == f"m{DEPTH_CAP}"
    # A call on the untraced local states nothing for the next link either.
    assert _origin(edges, "g", 7) == "-"


def test_the_origin_names_the_producing_call_as_its_own_stub_does(tmp_path: Path) -> None:
    """For EVERY stub of the fixture whose origin is a call written on the
    same line, the stub of that call on that line states the same facts:
    the origin is the producing call's stub, never a second reading of it."""
    edges = _stubs(tmp_path, (
        "class K(val rule: Rule) {\n"
        "    fun mk(n: Int): K = K(rule)\n"
        "    fun go(p: P) {\n"
        "        make().a()\n"
        "        p.one(1).two().three(3)\n"
        "        Util.make(1, 2).a()\n"
        "        super.base().a()\n"
        "        mk(1).a()\n"
        "        this.mk(2).a()\n"
        "        \"x\".trim().a()\n"
        "        rule.next()?.a()\n"
        "        make(1) { }.a()\n"
        "        listOf(1).map { it }.first().a()\n"
        "    }\n"
        "}\n"
    ), caller="K.go")
    keys = ("argument_count", "qualifier", "receiver_type_hint", "enclosing_class",
            "super_receiver", "call_construct")
    checked = 0
    for edge in edges:
        origin = (edge.meta or {}).get("receiver_origin")
        if not origin or origin["kind"] != "call":
            continue
        producing = [e for e in edges if e.line == edge.line
                     and e.meta.get("callee_name") == origin["callee"]]
        if not producing:
            continue  # the own member, bound by the analyzer (no stub)
        assert len(producing) == 1, (edge.line, origin)
        meta = producing[0].meta
        assert {k: meta[k] for k in keys if k in meta} == {
            k: origin[k] for k in keys if k in origin}, (edge.line, origin, meta)
        assert meta.get("receiver_origin") == origin.get("receiver"), (edge.line, origin)
        checked += 1
    # Reach: the chains of the fixture, the own member's two lines excepted.
    assert checked == 11, checked


def test_a_declaration_is_not_in_scope_in_its_own_initializer(tmp_path: Path) -> None:
    """``val client = client.newBuilder().build()``: the ``client`` the
    initializer calls on is the property, not the local being declared, so
    its stub states the property's origin and never the local's own chain.
    Control: the call on the local after it states the local's chain."""
    edges = _stubs(tmp_path, (
        "class T {\n"
        "    private val client = make()\n"
        "    fun go() {\n"
        "        val client = client.newBuilder().build()\n"     # 4
        "        client.newCall()\n"                             # 5
        "    }\n"
        "}\n"
    ), caller="T.go")
    made = _call("make", argument_count=0, enclosing_class="T")
    assert _origin(edges, "newBuilder", 4) == made  # its receiver IS the property
    stub = next(e for e in edges if e.line == 4 and e.meta["callee_name"] == "newBuilder")
    assert "receiver_type_hint" not in stub.meta
    assert _origin(edges, "build", 4) == _call(
        "newBuilder", argument_count=0, call_construct="method", receiver=made)
    assert _origin(edges, "newCall", 5) == _call(
        "build", argument_count=0, call_construct="method",
        receiver=_call("newBuilder", argument_count=0, call_construct="method",
                       receiver=made))


def test_a_declaration_that_writes_its_type_states_no_origin(tmp_path: Path) -> None:
    """``var client: OkHttpClient? = null`` is of the type it writes, even
    where the type map does not read it (a nullable type): its initializer
    says nothing of what the name holds later, and ``null`` is no origin of
    it. Control: the same declarations without a written type."""
    edges = _stubs(tmp_path, (
        "class B {\n"
        "    internal var client: OkHttpClient? = null\n"
        "    internal var other = null\n"
        "    fun go() {\n"
        "        client.newCall()\n"           # 5
        "        other.newCall()\n"            # 6
        "        val n: Conn? = make()\n        n.open()\n"     # 8
        "        val m = make()\n        m.open()\n"            # 10
        "    }\n"
        "}\n"
    ), caller="B.go")
    assert _origin(edges, "newCall", 5) == "-"
    assert _origin(edges, "newCall", 6) == _BUILTIN
    assert _origin(edges, "open", 8) == "-"
    assert _origin(edges, "open", 10) == _call("make", argument_count=0, enclosing_class="B")


def test_a_declaration_inside_another_declarations_initializer_binds_at_its_own_end(
    tmp_path: Path,
) -> None:
    """``private val runnable: Runnable = object : Runnable { override fun
    run() { val task: Task = next(); task.runOnce() } }``: the inner
    declarations bind when the walk leaves THEM, not when it leaves the
    property whose initializer holds them. Control: the same body in a
    method."""
    (tmp_path / "A.kt").write_text(
        "class T {\n"
        "    private val runnable: Runnable =\n"
        "        object : Runnable {\n"
        "            override fun run() {\n"
        "                val task: Task = next()\n"
        "                task.runOnce()\n"                  # 6
        "                val made = make()\n"
        "                made.go()\n"                       # 8
        "            }\n"
        "        }\n"
        "    fun control() {\n"
        "        val task: Task = next()\n"
        "        task.runOnce()\n"                          # 13
        "    }\n"
        "}\n"
    )
    result = analyze_kotlin(tmp_path)
    by_line = {e.line: e.meta or {} for e in result.edges
               if e.edge_type == "calls" and not e.is_resolved
               and (e.meta or {}).get("callee_name") in ("runOnce", "go")}
    assert by_line[13].get("receiver_type_hint") == "Task"
    assert by_line[6].get("receiver_type_hint") == "Task"
    assert by_line[8].get("receiver_origin") == _call(
        "make", argument_count=0, enclosing_class="T")
