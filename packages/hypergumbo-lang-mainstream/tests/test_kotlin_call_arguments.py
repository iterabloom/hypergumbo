# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a Kotlin call stub states about its arguments: ``meta["arguments"]``.

ADR-0064, "Step 1 after the rollout", ruling 2 (WI-tosut). Every unresolved
call and construction stub whose argument count is known lists, per argument
in the order written (a trailing lambda last), what the caller's own code
says it is, for the shared pass to choose among overloads by
(``overload_arity.best_by_arguments``):

* ``label`` for a named argument (``f(timeout = 1)``);
* ``type``: a literal's type in Kotlin's name; a parameter, local, property
  or ``catch`` parameter with a written type, as written; a construction of
  a repository type; a cast; ``this`` where it is the enclosing declaration;
* ``shape``: ``null``, or ``lambda`` for a lambda, an anonymous function or
  a callable reference;
* ``origin``: a call's result (inline or through a local bound to one), the
  same value a receiver's origin is;
* nothing, for everything else, and for a name whose type a smart cast may
  have changed.

The first half pins the entries, route by route, each with a control; the
second runs the analyzer and the linkers it hands its calls to.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from hypergumbo_core.ir import Edge
from hypergumbo_core.linkers.inherited_calls import link_inherited_calls
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_lang_mainstream.kotlin import analyze_kotlin

from _kotlin_linked import analyze_and_link


def _stubs(tmp_path: Path, source: str, caller: str = "go") -> list[Edge]:
    (tmp_path / "A.kt").write_text(source)
    result = analyze_kotlin(tmp_path)
    src = next(s.id for s in result.symbols if s.name == caller)
    return [e for e in result.edges if e.edge_type == "calls" and e.src == src
            and not e.is_resolved]


def _arguments(edges: list[Edge], line: int, callee: str | None = None) -> Any:
    """The ``arguments`` of the one stub on ``line`` (of ``callee``);
    ``"-"`` where it states none."""
    found = [e for e in edges if e.line == line
             and (callee is None or (e.meta or {}).get("callee_name") == callee)]
    assert len(found) == 1, (line, [(e.line, e.meta) for e in edges])
    return (found[0].meta or {}).get("arguments", "-")


def test_literals_state_kotlins_own_type_names(tmp_path: Path) -> None:
    edges = _stubs(tmp_path, (
        "fun go(x: Int) {\n"
        "    f(\"s\", \"a$x\", \"\"\"m\"\"\", 'c', true, false)\n"            # 2
        "    f(1, 0x1F, 0b101, 1_000, 1L, 3000000000, -1, +2L)\n"            # 3
        "    f(1.0, 1e3, 1f, 2.5F, -1.5f)\n"                                 # 4
        "    f(1u, 2UL)\n"                                                   # 5
        "}\n"
    ))
    assert _arguments(edges, 2) == [
        {"type": "String"}, {"type": "String"}, {"type": "String"}, {"type": "Char"},
        {"type": "Boolean"}, {"type": "Boolean"},
    ]
    assert _arguments(edges, 3) == [
        {"type": "Int"}, {"type": "Int"}, {"type": "Int"}, {"type": "Int"},
        {"type": "Long"}, {"type": "Long"}, {"type": "Int"}, {"type": "Long"},
    ]
    assert _arguments(edges, 4) == [
        {"type": "Double"}, {"type": "Double"}, {"type": "Float"}, {"type": "Float"},
        {"type": "Float"},
    ]
    # An unsigned literal takes the type the parameter expects (UInt,
    # ULong, ...): nothing definite.
    assert _arguments(edges, 5) == [{}, {}]


def test_labels_null_and_lambda_shapes(tmp_path: Path) -> None:
    edges = _stubs(tmp_path, (
        "class Foo\n"
        "fun h() {}\n"
        "fun go() {\n"
        "    f(timeout = 1, name = null, \"x\")\n"                            # 4
        "    f({ it }, fun(a: Int) = a, ::h, Foo::bar, this::equals)\n"       # 5
        "    f(Foo::class, Foo::class.java)\n"                                # 6
        "}\n"
    ))
    assert _arguments(edges, 4) == [
        {"label": "timeout", "type": "Int"}, {"label": "name", "shape": "null"},
        {"type": "String"},
    ]
    assert _arguments(edges, 5) == [{"shape": "lambda"}] * 5
    # Control: a class reference is a KClass, not a function.
    assert _arguments(edges, 6) == [{}, {}]


def test_a_trailing_lambda_is_the_last_argument_and_counted(tmp_path: Path) -> None:
    edges = _stubs(tmp_path, (
        "fun go() {\n"
        "    check(\"x\") { 1 }\n"            # 2: hangs on an outer call
        "    run { 2 }\n"                     # 3: no parentheses
        "    both(1, { 3 }) { 4 }\n"          # 4
        "    h()(1) { }\n"                    # 5: the lambda is the outer call's
        "    f(*xs)\n"                        # 6: a spread: no count, no list
        "}\n"
    ))
    assert _arguments(edges, 2, "check") == [{"type": "String"}, {"shape": "lambda"}]
    assert _arguments(edges, 3, "run") == [{"shape": "lambda"}]
    assert _arguments(edges, 4, "both") == [{"type": "Int"}, {"shape": "lambda"}, {"shape": "lambda"}]
    assert _arguments(edges, 5, "h") == []
    assert _arguments(edges, 6, "f") == "-"
    for edge in edges:
        meta = edge.meta or {}
        if "arguments" in meta:
            assert len(meta["arguments"]) == meta["argument_count"], meta


def test_written_types_of_parameters_locals_and_properties(tmp_path: Path) -> None:
    edges = _stubs(tmp_path, (
        "class Foo\n"
        "class C(val prop: List<String>?, plain: Foo) {\n"
        "    val field: Map<String, Foo> = mapOf()\n"
        "    fun go(a: String?, b: () -> Unit, o: Any, vararg xs: Int) {\n"
        "        val l: Foo = make()\n"
        "        val made = Foo()\n"
        "        val n = 5\n"
        "        val cast = o as CharSequence\n"
        "        f(a, b, xs, l, made, n, cast, prop, field)\n"     # 9
        "        f(plain, unknown)\n"                                # 10
        "        try { } catch (e: IllegalStateException) { f(e) }\n"  # 11
        "    }\n"
        "}\n"
    ), caller="C.go")
    assert _arguments(edges, 9, "f") == [
        {"type": "String?"}, {"type": "() -> Unit"},
        # A vararg parameter is an array inside the function: nothing.
        {},
        {"type": "Foo"}, {"type": "Foo"}, {"type": "Int"}, {"type": "CharSequence"},
        {"type": "List<String>?"}, {"type": "Map<String, Foo>"},
    ]
    # A plain constructor parameter is no property: a method does not see it.
    assert _arguments(edges, 10, "f") == [{}, {}]
    assert _arguments(edges, 11, "f") == [{"type": "IllegalStateException"}]


def test_a_name_another_declaration_shadows_states_nothing(tmp_path: Path) -> None:
    """A lambda's parameter, ``it``, a loop variable, a destructured name, a
    setter's ``value`` and a local nothing types each hide an outer typed
    name of theirs; a property of another class closes with its class."""
    edges = _stubs(tmp_path, (
        "class Other {\n"
        "    val q: String = \"\"\n"
        "}\n"
        "class C {\n"
        "    var v: Int = 0\n"
        "        set(value) { f(value) }\n"                                       # 6
        "    fun go(a: String, it: String, i: String, p: String, d: String) {\n"
        "        items.forEach { a -> f(a) }\n"                                   # 8
        "        items.forEach { f(it) }\n"                                       # 9
        "        for (i in 0..3) f(i)\n"                                          # 10
        "        items.forEach { (p, x) -> f(p) }\n"                              # 11
        "        val (d, e) = pair\n"
        "        f(d)\n"                                                          # 13
        "        val a2 = if (ok) a else a\n"
        "        f(a, it, i, p, q)\n"                                             # 15
        "        items.forEach { t: Long -> f(t) }\n"                             # 16
        "    }\n"
        "}\n"
    ), caller="C.go")
    assert _arguments(edges, 8, "f") == [{}]
    assert _arguments(edges, 9, "f") == [{}]
    assert _arguments(edges, 10, "f") == [{}]
    assert _arguments(edges, 11, "f") == [{}]
    assert _arguments(edges, 13, "f") == [{}]
    # Control: out of the lambda and the loop, each is the parameter again;
    # ``q`` is ``Other``'s property, not one ``C`` declares.
    assert _arguments(edges, 15, "f") == [
        {"type": "String"}, {"type": "String"}, {"type": "String"}, {"type": "String"}, {},
    ]
    # A lambda parameter with a written type is of that type.
    assert _arguments(edges, 16, "f") == [{"type": "Long"}]


def test_a_local_nothing_types_hides_an_outer_typed_name(tmp_path: Path) -> None:
    edges = _stubs(tmp_path, (
        "class C(val a: String, val b: String) {\n"
        "    fun go() {\n"
        "        f(a, b)\n"                              # 3
        "        val a = if (ok) 1 else 2\n"
        "        val b by lazy { 1 }\n"
        "        f(a, b)\n"                              # 6
        "    }\n"
        "}\n"
    ), caller="C.go")
    assert _arguments(edges, 3, "f") == [{"type": "String"}, {"type": "String"}]
    assert _arguments(edges, 6, "f") == [{}, {}]


def test_a_local_whose_initializer_holds_a_lambda_keeps_its_type(tmp_path: Path) -> None:
    """The lambda in ``val x: Foo = run { .. }`` closes before ``x`` is
    bound: ``x`` is bound in the function, not in the lambda."""
    edges = _stubs(tmp_path, (
        "class Foo\n"
        "fun go() {\n"
        "    val x: Foo = run { val y = 1; Foo() }\n"
        "    f(x)\n"                                       # 4
        "}\n"
    ))
    assert _arguments(edges, 4, "f") == [{"type": "Foo"}]


def test_a_smart_cast_name_states_nothing(tmp_path: Path) -> None:
    """``is`` / ``as`` on a name, a ``when`` subject tested with ``is``, or an
    assignment to it, may change its type for the calls after it: the
    function's calls after the test state nothing for it; a call before it,
    and another function's, still do."""
    edges = _stubs(tmp_path, (
        "open class Base\n"
        "class Derived : Base()\n"
        "fun go(x: Base, y: Base, z: Base, w: Base, v: Base, u: Base) {\n"
        "    g(x); if (x is Derived) f(x)\n"              # 4
        "    when (y) { is Derived -> f(y) }\n"           # 5
        "    z as Derived\n"
        "    f(z)\n"                                      # 7
        "    var w2: Base = w\n"
        "    w2 = Derived()\n"
        "    f(w2)\n"                                     # 10
        "    if (this.v is Derived) f(v)\n"               # 11
        "    when (u) { else -> {} }; u.x = 1; f(u)\n"    # 12
        "}\n"
        "fun other(x: Base) {\n"
        "    f(x)\n"                                      # 15
        "}\n"
    ))
    assert _arguments(edges, 4, "g") == [{"type": "Base"}]
    assert _arguments(edges, 4, "f") == [{}]
    assert _arguments(edges, 5, "f") == [{}]
    assert _arguments(edges, 7, "f") == [{}]
    assert _arguments(edges, 10, "f") == [{}]
    assert _arguments(edges, 11, "f") == [{}]
    # Controls: a name no test touches (a ``when`` on it with no ``is``
    # branch, an assignment to a property of it); the same name in another
    # function.
    assert _arguments(edges, 12, "f") == [{"type": "Base"}]
    other = _stubs(tmp_path, (tmp_path / "A.kt").read_text(), caller="other")
    assert _arguments(other, 15, "f") == [{"type": "Base"}]


def test_a_cast_in_a_calls_own_arguments_retypes_the_ones_after_it(tmp_path: Path) -> None:
    edges = _stubs(tmp_path, (
        "open class Base\n"
        "class Derived : Base()\n"
        "fun go(x: Base, y: Base, z: Base) {\n"
        "    f(x as Derived, x)\n"                    # 4
        "    h(y, y as Derived)\n"                    # 5
        "    g({ z as Derived }, z)\n"                # 6
        "}\n"
    ))
    assert _arguments(edges, 4, "f") == [{"type": "Derived"}, {}]
    assert _arguments(edges, 5, "h") == [{"type": "Base"}, {"type": "Derived"}]
    # A lambda's body has not run when the next argument is evaluated.
    assert _arguments(edges, 6, "g") == [{"shape": "lambda"}, {"type": "Base"}]


def _f_arguments(tmp_path: Path, source: str) -> dict[int, Any]:
    """The ``arguments`` of every stub of ``f`` in ``source``, by line."""
    (tmp_path / "A.kt").write_text(source)
    return {
        e.line: (e.meta or {}).get("arguments") for e in analyze_kotlin(tmp_path).edges
        if e.edge_type == "calls" and not e.is_resolved
        and (e.meta or {}).get("callee_name") == "f"
    }


def test_this_is_the_enclosing_declaration_where_that_is_definite(tmp_path: Path) -> None:
    assert _f_arguments(tmp_path, (
        "class Foo\n"
        "class C {\n"
        "    init { f(this) }\n"                         # 3
        "    fun go() {\n"
        "        f(this)\n"                              # 5
        "        f(this@C)\n"                            # 6
        "    }\n"
        "}\n"
        "fun Foo.ext() { f(this) }\n"                    # 9
        "object Single { fun s() { f(this) } }\n"        # 10
        "fun top() { f(this) }\n"                        # 11
        "class Holder { object Nested { fun n() { f(this) } } }\n"   # 12
    )) == {
        3: [{"type": "C"}], 5: [{"type": "C"}],
        # A label may name a lambda: nothing.
        6: [{}],
        # An extension's ``this`` is its receiver.
        9: [{"type": "Foo"}],
        # An ``object``'s symbol records no supertypes: nothing.
        10: [{}],
        # A top-level function has no ``this``.
        11: [{}],
        # Nor is an ``object``'s ``this`` the class around it.
        12: [{}],
    }


def test_this_in_a_lambda_an_object_a_companion_and_an_enum_constant(tmp_path: Path) -> None:
    """A lambda may have a receiver, an object literal is anonymous, a
    companion is a type of its own and an enum constant's body a subclass:
    nothing is stated for ``this`` in any of them."""
    assert _f_arguments(tmp_path, (
        "class C {\n"
        "    fun go() {\n"
        "        run { f(this) }\n"                                                 # 3
        "        val o = object : Runnable { override fun run() { f(this) } }\n"    # 4
        "    }\n"
        "    companion object { fun z() { f(this) } }\n"                           # 6
        "}\n"
        "enum class E { A { override fun m() { f(this) } }; open fun m() {} }\n"    # 8
    )) == {3: [{}], 4: [{}], 6: [{}], 8: [{}]}


def test_a_construction_of_a_repository_type_states_the_type(tmp_path: Path) -> None:
    edges = _stubs(tmp_path, (
        "class Foo { class Bar }\n"
        "class Box<T>\n"
        "fun Lower() = 1\n"
        "fun go() {\n"
        "    f(Foo(), Foo.Bar(), Box<String>(), Foo() { })\n"     # 5
        "    f(Lower(), File(\"p\"), make(), h()(1))\n"           # 6
        "}\n"
    ))
    assert _arguments(edges, 5, "f") == [
        {"type": "Foo"}, {"type": "Foo.Bar"}, {"type": "Box<String>"}, {"type": "Foo"},
    ]
    # Controls: a function, a type the repository does not declare, and a
    # call: a function's result is stated by where it came from.
    assert _arguments(edges, 6, "f") == [
        {"origin": {"kind": "call", "callee": "Lower", "argument_count": 0}},
        {"origin": {"kind": "call", "callee": "File", "argument_count": 1}},
        {"origin": {"kind": "call", "callee": "make", "argument_count": 0}},
        # A call of what a call returns names nothing to state.
        {},
    ]


def test_a_call_result_states_the_origin_a_receiver_would(tmp_path: Path) -> None:
    """The argument ``server.url("/")`` states the origin a call ON it would
    state as its receiver: one builder, so they cannot drift apart."""
    edges = _stubs(tmp_path, (
        "class Server { fun url(p: String): String = p }\n"
        "fun go(server: Server) {\n"
        "    b.url(server.url(\"/\"))\n"                    # 3
        "    server.url(\"/\").trim()\n"                    # 4
        "    val made = server.url(\"/\")\n"
        "    f(made, (made)!!)\n"                           # 6
        "    f(x.y)\n"                                      # 7
        "}\n"
    ))
    url = {"kind": "call", "callee": "url", "argument_count": 1,
           "receiver_type_hint": "Server", "call_construct": "method"}
    outer = [e for e in edges if e.line == 3 and "receiver_type_hint" not in e.meta]
    assert [e.meta["arguments"] for e in outer] == [[{"origin": url}]]
    trim = next(e for e in edges if (e.meta or {}).get("callee_name") == "trim")
    assert trim.meta["receiver_origin"] == url
    assert _arguments(edges, 6, "f") == [{"origin": url}, {"origin": url}]
    # Control: a property of another value is traced by nothing.
    assert _arguments(edges, 7, "f") == [{}]


def test_a_cast_states_its_type_and_nullable_marks_are_kept(tmp_path: Path) -> None:
    edges = _stubs(tmp_path, (
        "fun go(x: Any, y: String?) {\n"
        "    f(x as String, x as? List<Int>, y!!, (y), y ?: return)\n"   # 2
        "}\n"
    ))
    assert _arguments(edges, 2, "f") == [
        {"type": "String"}, {"type": "List<Int>?"}, {"type": "String"},
        {"type": "String?"}, {"type": "String"},
    ]


def test_a_std_stream_call_states_its_arguments(tmp_path: Path) -> None:
    edges = _stubs(tmp_path, "fun go() {\n    System.out.println(\"x\")\n}\n")
    assert _arguments(edges, 2, "println") == [{"type": "String"}]


def test_a_string_concatenation_is_a_string(tmp_path: Path) -> None:
    """``"a" + x`` is ``String.plus``, whatever ``x`` is: a ``String``; so
    is a sum whose left side is one, or a ``String?`` (``String?.plus``).
    A sum of anything else states nothing."""
    edges = _stubs(tmp_path, (
        "fun go(s: String?, n: Int, x: Any) {\n"
        "    f(\"a\" + x, \"a\" + x + 1, s + n, (\"a\") + x)\n"     # 2
        "    f(n + 1, x + \"a\", n - 1)\n"                            # 3
        "}\n"
    ))
    assert _arguments(edges, 2, "f") == [{"type": "String"}] * 4
    assert _arguments(edges, 3, "f") == [{}, {}, {}]


def test_an_enum_entry_an_object_and_an_object_literal(tmp_path: Path) -> None:
    """``Color.RED`` is a ``Color``; ``object : T { }`` with one supertype
    is a ``T`` (a subclass of it no other type is a supertype of); a
    reference to an ``object`` states nothing. Controls: a
    companion's property, a class's name, a value's property, an object
    literal with two supertypes or none, a property of a call's result, a
    name a local holds."""
    edges = _stubs(tmp_path, (
        "package a.b\n"
        "enum class Color { RED, GREEN; val shade = 1 }\n"
        "object Single\n"
        "class Outer { object Inner; companion object { val C = 1 } }\n"
        "open class Base\n"
        "interface Face\n"
        "fun go(c: Color) {\n"
        "    f(Color.RED, a.b.Color.GREEN, Single, Outer.Inner, Single())\n"   # 8
        "    f(object : Base() {}, object : Face {})\n"                      # 9
        "    f(Color.shade, Outer.C, Outer, c.RED, object : Base(), Face {}, object {}, make().RED)\n"  # 10
        "    val Single = 1\n"
        "    f(Single)\n"                                                    # 12
        "    val Color = Outer()\n"
        "    f(Color.RED)\n"                                                 # 14
        "}\n"
    ))
    assert _arguments(edges, 8, "f") == [
        {"type": "Color"}, {"type": "a.b.Color"},
        # An ``object``'s symbol records no supertypes (no ``base_classes``,
        # no inheritance edge): stating its type would read as a type with
        # none, and drop the overload that takes its supertype. ``Single()``
        # is its ``invoke``.
        {}, {}, {"origin": {"kind": "call", "callee": "Single", "argument_count": 0}},
    ]
    assert _arguments(edges, 9, "f") == [{"type": "Base"}, {"type": "Face"}]
    assert _arguments(edges, 10, "f") == [{}, {}, {}, {}, {}, {}, {}]
    assert _arguments(edges, 12, "f") == [{"type": "Int"}]
    # A local named like the enum: ``Color.RED`` is a property of it.
    assert _arguments(edges, 14, "f") == [{}]


# ---------------------------------------------------------------------------
# Through the linkers.
# ---------------------------------------------------------------------------

def _targets(result: Any, caller: str) -> list[tuple[int, str]]:
    """(line, target's signature) of each resolved call from ``caller``."""
    by_id = {s.id: s for s in result.symbols}
    src = next(s.id for s in result.symbols if s.name == caller)
    return sorted(
        (e.line, f"{by_id[e.dst].name}{by_id[e.dst].signature}")
        for e in result.edges
        if e.edge_type == "calls" and e.is_resolved and e.src == src and e.dst in by_id
    )


_BUILDER = (
    "package okhttp3\n\n"
    "import java.net.URL\n\n"
    "class HttpUrl\n"
    "class Request {\n"
    "    class Builder {\n"
    "        fun url(url: HttpUrl): Builder = this\n"
    "        fun url(url: String): Builder = this\n"
    "        fun url(url: URL): Builder = this\n"
    "        fun header(name: String, value: String): Builder = this\n"
    "        fun header(name: String, value: Long): Builder = this\n"
    "    }\n"
    "}\n"
    "class Server {\n"
    "    fun url(path: String): HttpUrl = HttpUrl()\n"
    "}\n"
)


def test_end_to_end_the_stated_arguments_choose_the_overload(tmp_path: Path) -> None:
    (tmp_path / "okhttp3").mkdir()
    (tmp_path / "okhttp3" / "Request.kt").write_text(_BUILDER)
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "Use.kt").write_text(
        "package app\n\n"
        "import okhttp3.Request\n"
        "import okhttp3.Server\n\n"
        "fun literal(b: Request.Builder) {\n"
        "    b.url(\"http://x\")\n"                     # 7
        "}\n"
        "fun origin(b: Request.Builder, server: Server) {\n"
        "    b.url(server.url(\"/\"))\n"                # 10
        "}\n"
        "fun count(b: Request.Builder, s: String) {\n"
        "    b.header(\"a\", s)\n"                      # 13
        "    b.header(\"a\", 1L)\n"                     # 14
        "}\n"
        "fun unknown(b: Request.Builder, s: Any?) {\n"
        "    b.url(listOf(s).first())\n"               # 17
        "}\n"
    )
    result = analyze_and_link(tmp_path)
    assert _targets(result, "literal") == [(7, "Builder.url(url: String): Builder")]
    assert _targets(result, "origin") == [
        (10, "Builder.url(url: HttpUrl): Builder"),
        (10, "Server.url(path: String): HttpUrl"),
    ]
    assert _targets(result, "count") == [
        (13, "Builder.header(name: String, value: String): Builder"),
        (14, "Builder.header(name: String, value: Long): Builder"),
    ]
    # Control: an argument nothing states leaves the three tied: no edge.
    assert _targets(result, "unknown") == []


# ---------------------------------------------------------------------------
# The analyzer's own pick among the enclosing type's overloads.
# ---------------------------------------------------------------------------

_OWN = (
    "package a\n\n"
    "class D {\n"
    "    fun put(x: String) {}\n"              # 4
    "    fun put(x: Int) {}\n"                 # 5
    "    fun one(x: Long) {}\n"                # 6
    "    fun lit() { put(\"a\") }\n"          # 7
    "    fun self() { this.put(1) }\n"         # 8
    "    fun any(y: Any) { put(y) }\n"         # 9
    "    fun single() { one(1L) }\n"           # 10
    "    fun spread(s: String) { put(*arrayOf(s)) }\n"   # 11
    "}\n"
)


def test_the_own_member_tied_on_the_count_is_reported_with_its_arguments(
    tmp_path: Path,
) -> None:
    """Two ``put`` take one argument: the analyzer does not pick by
    declaration order; it reports the call with its arguments, and the
    shared pass chooses (``put("a")``, ``this.put(1)``) or leaves it tied
    (``put(y)``, ``y: Any``). ``one(1L)`` has one overload and is bound
    here; a spread has no count, and the last declared is kept."""
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "D.kt").write_text(_OWN)
    analyzed = analyze_kotlin(tmp_path)
    own = {e.line for e in analyzed.edges if e.edge_type == "calls" and e.is_resolved}
    stubs = {e.line: e for e in analyzed.edges if e.edge_type == "calls"
             and not e.is_resolved and (e.meta or {}).get("callee_name") == "put"}
    assert own == {10, 11}
    assert stubs[7].meta["arguments"] == [{"type": "String"}]
    assert stubs[7].meta["enclosing_class"] == "D"
    assert stubs[8].meta["arguments"] == [{"type": "Int"}]
    assert stubs[9].meta["arguments"] == [{"type": "Any"}]

    result = analyze_and_link(tmp_path)
    assert _targets(result, "D.lit") == [(7, "D.put(x: String)")]
    assert _targets(result, "D.self") == [(8, "D.put(x: Int)")]
    assert _targets(result, "D.single") == [(10, "D.one(x: Long)")]
    assert _targets(result, "D.spread") == [(11, "D.put(x: Int)")]
    assert _targets(result, "D.any") == []
    # The pass refuses it with both overloads as its candidates.
    refused = dict(link_inherited_calls(LinkerContext(
        repo_root=tmp_path, symbols=analyzed.symbols, edges=list(analyzed.edges),
        import_scopes=analyzed.import_scopes,
    )).refused)
    starts = {s.id: s.span.start_line for s in analyzed.symbols if s.name == "D.put"}
    assert sorted(starts[c] for c in refused[stubs[9].id]) == [4, 5]


def test_end_to_end_an_object_argument_drops_no_overload(tmp_path: Path) -> None:
    """``addInterceptor(Brotli)``, ``object Brotli : Compression()``, among
    ``(Interceptor)`` and ``((Chain) -> Response)``: the object's symbol
    records no supertypes, so a stated ``Brotli`` would read as a type with
    none and drop ``(Interceptor)``, the overload the source means. It
    states nothing, and the call stays tied; an ``Interceptor`` beside it
    is decided."""
    (tmp_path / "okhttp3").mkdir()
    (tmp_path / "okhttp3" / "Client.kt").write_text(
        "package okhttp3\n\n"
        "fun interface Interceptor { fun intercept(chain: Chain): Response }\n"
        "interface Chain\n"
        "class Response\n"
        "open class Compression : Interceptor {\n"
        "    override fun intercept(chain: Chain): Response = Response()\n"
        "}\n"
        "object Brotli : Compression()\n"
        "class Builder {\n"
        "    fun addInterceptor(interceptor: Interceptor): Builder = this\n"
        "    fun addInterceptor(block: (chain: Chain) -> Response): Builder = this\n"
        "}\n"
    )
    (tmp_path / "okhttp3" / "Use.kt").write_text(
        "package okhttp3\n\n"
        "fun viaObject(b: Builder) {\n"
        "    b.addInterceptor(Brotli)\n"
        "}\n"
        "fun viaType(b: Builder, i: Interceptor) {\n"
        "    b.addInterceptor(i)\n"
        "}\n"
    )
    result = analyze_and_link(tmp_path)
    assert _targets(result, "viaObject") == []
    assert _targets(result, "viaType") == [
        (7, "Builder.addInterceptor(interceptor: Interceptor): Builder")]


def test_end_to_end_a_trailing_lambda_takes_the_function_typed_overload(
    tmp_path: Path,
) -> None:
    """``check("x") { .. }`` among ``(String, () -> List<T>)`` and
    ``(String, List<T>)``: the trailing lambda is the last argument, and a
    lambda fits a parameter written as a function type exactly. Control: a
    list argument nothing types leaves the two tied."""
    (tmp_path / "pin").mkdir()
    (tmp_path / "pin" / "Pinner.kt").write_text(
        "package pin\n\n"
        "class Cert\n"
        "class Pinner {\n"
        "    fun check(host: String, certs: List<Cert>) {}\n"
        "    fun check(host: String, certsFn: () -> List<Cert>) {}\n"
        "}\n"
        "fun lazy(p: Pinner) {\n"
        "    p.check(\"x\") { listOf(Cert()) }\n"           # 9
        "}\n"
        "fun eager(p: Pinner) {\n"
        "    p.check(\"x\", listOf(Cert()))\n"
        "}\n"
    )
    result = analyze_and_link(tmp_path)
    assert [t for t in _targets(result, "lazy") if "check" in t[1]] == [
        (9, "Pinner.check(host: String, certsFn: () -> List<Cert>)")]
    assert [t for t in _targets(result, "eager") if "check" in t[1]] == []
