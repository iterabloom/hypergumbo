# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/kotlin.py
"""A Kotlin primary constructor written in the source is a ``constructor``
symbol (WI-bajik).

``class C(a: Int)`` and ``class C private constructor(a: Int)`` write a
constructor, with parameters, as ``constructor(a: Int)`` in the body does;
the secondary one was a symbol and the primary one was not, so a
construction had no constructor of the class to reach when the class
writes only a primary one. A class that writes no parameter list gets
none: the constructor Kotlin synthesizes is not source.

Each test asserts the new symbol first and has a control: what already
emitted keeps its id, its anchoring and its facts.
"""

from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.kotlin import analyze_kotlin


def _analyze(tmp_path: Path, source: str):
    (tmp_path / "A.kt").write_text(source)
    return analyze_kotlin(tmp_path)


def _constructors(result) -> list:
    return sorted(
        (s for s in result.symbols if s.kind == "constructor"),
        key=lambda s: (s.span.start_line, s.span.start_col),
    )


_SHAPES = """package p

import javax.inject.Inject

/** The doc of C. */
class C private constructor(val a: Int, b: String = "x", vararg c: Int) {
    constructor(s: String) : this(s.length)
}

class D @Inject constructor(x: Int)

data class E(val x: Int, var y: String = "")

class NoList { fun h() = 1 }

class OnlySecondary {
    constructor(a: Int)
}

class Empty()

object O { fun f() = 1 }

interface I { fun g() }
"""


def test_a_written_primary_constructor_is_a_symbol(tmp_path: Path) -> None:
    result = _analyze(tmp_path, _SHAPES)
    by_class = {}
    for ctor in _constructors(result):
        by_class.setdefault(ctor.name, []).append(ctor)
    primary, secondary = by_class["C.constructor"]
    assert primary.kind == "constructor"
    assert primary.qualified_name == "p.C.constructor"
    assert primary.signature == "(a: Int, b: String, vararg c: Int)"
    assert primary.meta["parameters"] == [
        {"name": "a", "type": "Int", "default": False},
        {"name": "b", "type": "String", "default": True},
        {"name": "c", "type": "Int", "default": False, "variadic": True},
    ]
    # Spanned by the ``primary_constructor`` node: its modifiers and its list.
    assert (primary.span.start_line, primary.span.start_col) == (6, 8)
    assert primary.modifiers == ["private"]
    assert primary.is_exported is False
    assert primary.stable_id is not None
    assert primary.stable_id != secondary.stable_id
    # Control: the secondary constructor is what it was.
    assert secondary.signature == "(s: String)"
    assert secondary.span.start_line == 7


def test_what_writes_a_parameter_list_gets_one_and_nothing_else_does(tmp_path: Path) -> None:
    names = [c.name for c in _constructors(_analyze(tmp_path, _SHAPES))]
    assert names == [
        "C.constructor", "C.constructor", "D.constructor", "E.constructor",
        "OnlySecondary.constructor", "Empty.constructor",
    ]
    empty = [c for c in _constructors(_analyze(tmp_path, _SHAPES)) if c.name == "Empty.constructor"]
    assert empty[0].meta["parameters"] == []
    assert empty[0].signature == "()"


def test_the_annotation_of_a_primary_constructor_is_on_the_constructor(tmp_path: Path) -> None:
    """``class D @Inject constructor(..)``: the annotation is written on the
    constructor and recorded there; the class carries none, as before."""
    result = _analyze(tmp_path, _SHAPES)
    d_ctor = next(c for c in _constructors(result) if c.name == "D.constructor")
    assert [a["name"] for a in d_ctor.meta["decorators"]] == ["Inject"]
    d_class = next(s for s in result.symbols if s.name == "D" and s.kind == "class")
    assert "decorators" not in (d_class.meta or {})
    decorated = [e for e in result.edges if e.edge_type == "decorated_by"]
    assert [e.src for e in decorated] == [d_ctor.id]


def test_property_parameters_stay_fields(tmp_path: Path) -> None:
    """Control: ``val`` / ``var`` in the list are still properties, a plain
    parameter still none."""
    names = {s.name: s.kind for s in _analyze(tmp_path, _SHAPES).symbols}
    assert names["C.a"] == "field"
    assert names["E.x"] == names["E.y"] == "field"
    assert "C.b" not in names and "D.x" not in names


def test_the_class_keeps_its_doc_comment(tmp_path: Path) -> None:
    """The KDoc above the class is the class's; the constructor written on
    the class's line states none of its own."""
    result = _analyze(tmp_path, _SHAPES)
    c_class = next(s for s in result.symbols if s.name == "C" and s.kind == "class")
    primary = _constructors(result)[0]
    assert c_class.docstring is not None and "doc of C" in c_class.docstring
    assert primary.docstring is None


_KINDS = """package p

@JvmInline value class V(val raw: Int)

annotation class Ann(val name: String)

enum class Color(val rgb: Int) { RED(1), GREEN(2) }

class Outer(val o: Int) {
    class Nested(val q: Int)
    inner class Inner(r: Int)
}

class Generic<T>(val t: T)

fun local(): Any {
    class Local(val z: Int)
    return Local(1)
}
"""


def test_every_class_kind_and_place_that_writes_a_list(tmp_path: Path) -> None:
    ctors = {c.qualified_name: c for c in _constructors(_analyze(tmp_path, _KINDS))}
    assert sorted(ctors) == sorted([
        "p.V.constructor", "p.Ann.constructor", "p.Color.constructor",
        "p.Outer.constructor", "p.Outer.Nested.constructor", "p.Outer.Inner.constructor",
        "p.Generic.constructor", "p.Local.constructor",
    ])
    assert ctors["p.Outer.Nested.constructor"].name == "Nested.constructor"
    assert ctors["p.Generic.constructor"].signature == "(t: T)"
    # Nested and outer constructors with one parameter list do not tie.
    assert ctors["p.Outer.constructor"].stable_id != ctors["p.Outer.Nested.constructor"].stable_id


def test_a_secondary_on_the_primary_s_line_keeps_its_id(tmp_path: Path) -> None:
    """Two constructors on one line: the one that was a symbol keeps the
    plain id, and the primary takes its column (``distinguish_same_line_id``)."""
    result = _analyze(tmp_path, "package p\nclass L(a: Int) { constructor(s: String) : this(1) }\n")
    primary, secondary = _constructors(result)
    assert primary.signature == "(a: Int)"
    assert "@" not in secondary.id
    assert "@" in primary.id


_ANCHORS = """package p

fun foo(): Int = 1

open class Base(n: Int)

class C(val x: Int = foo()) : Base(foo()) {
    val y = foo()
    init { foo() }
    fun m() { foo() }
}
"""


def test_calls_in_defaults_initializers_and_init_blocks_stay_on_the_class(tmp_path: Path) -> None:
    """The constructor is a symbol now; what runs on every construction is
    still drawn from the class, and a method's call from the method."""
    result = _analyze(tmp_path, _ANCHORS)
    syms = {s.name: s for s in result.symbols}
    assert syms["C.constructor"].kind == "constructor"
    sources = sorted(
        (e.src, e.line) for e in result.edges
        if e.edge_type == "calls" and e.dst.endswith(":foo:unresolved")
    )
    assert {src for src, _ in sources} == {syms["C"].id, syms["C.m"].id}
    assert sorted({line for src, line in sources if src == syms["C"].id}) == [7, 8, 9]


def test_a_list_that_does_not_parse_states_no_parameters(tmp_path: Path) -> None:
    """A parameter lost to a parse error would read as one the constructor
    does not take: the arity is unknown, so the key is not written."""
    result = _analyze(tmp_path, "package p\nclass B(a: Int, b: Int = ) { }\nclass G(val x: Int)\n")
    ctors = {c.name: c for c in _constructors(result)}
    assert ctors["B.constructor"].kind == "constructor"
    assert "parameters" not in (ctors["B.constructor"].meta or {})
    # Control: a list that parses states its parameters.
    assert ctors["G.constructor"].meta["parameters"] == [
        {"name": "x", "type": "Int", "default": False},
    ]


def test_a_list_outside_any_class_is_no_constructor(tmp_path: Path) -> None:
    """A class lost to a parse error leaves its parameter list under an
    ERROR node: it emits no class symbol, and no constructor either."""
    result = _analyze(
        tmp_path,
        "package p\nclass Kept(b: Int)\nclass Outer {\n    class Inner(a: Int) : B(a) {\n"
        "        fun f( { }\n    }\n    fun g() = 1\n}\n",
    )
    assert [c.name for c in _constructors(result)] == ["Kept.constructor"]
    assert not any(s.name in ("Outer", "Inner") for s in result.symbols)
