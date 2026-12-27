# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/construction.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/inherited_calls.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/finalize.py
"""A Kotlin construction is ``instantiates``, and calls the constructor it
selects (WI-bajik).

Kotlin writes a construction as a call (``Request(url)``). Once the
inherited-calls pass binds such a call to a ``class`` of the repository it is
a construction: an ``instantiates`` edge to the class, at every site, and a
``calls`` edge marked ``call_construct="constructor"``, same caller and line,
to the ONE constructor the call selects (``construction.chosen_initializer``). The candidates are
the constructors the class contains within its own span, and every
``operator fun invoke`` it contains: a companion's runs for ``V(..)`` instead
of a constructor, an instance's never does, and the map does not tell them
apart, so each competes; a class that writes no constructor has the one Kotlin synthesizes,
which no symbol stands for, and then no constructor is a candidate, so nothing is
chosen. The count takes no preference for
fewer defaults; the stated argument types decide among the ones it leaves;
a tie leaves the type edge alone.

The tests run the Kotlin analyzer, the containment linker (the candidates)
and the inherited-calls pass, the production path. Each asserts the edge it
is about first and has a control.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.analyze.base import make_unresolved_edge
from hypergumbo_core.arbitration import BUILTIN_POLICY
from hypergumbo_core.construction import (
    _CHOSEN_INITIALIZER_LANGUAGES,
    constructed_by_a_call,
)
from hypergumbo_core.finalize import _demote_stubs_a_pass_answered
from hypergumbo_core.import_scope import ImportScope
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers.containment import link_containment
from hypergumbo_core.linkers.inherited_calls import _within, link_inherited_calls
from hypergumbo_core.linkers.registry import LinkerContext, get_all_linkers
from hypergumbo_core.pass_metadata import _resolve_linker_pass_id
from hypergumbo_lang_mainstream.kotlin import analyze_kotlin

_SHAPES = """package p

class Plain { fun h() = 1 }

class K(a: Int) {
    constructor(s: String) : this(s.length)
}

class Builder {
    constructor()
    internal constructor(other: Builder)
    fun build(): Req = Req(this)
}

class Req internal constructor(builder: Builder) {
    constructor(url: String, method: String = "GET") : this(Builder())
}

class V(a: Int) {
    companion object {
        operator fun invoke(s: String): V = V(s.length)
    }
}

fun interface Handler { fun handle(): Int }

class Outer {
    class Nested(val q: Int)
    fun make() = Nested(1)
}

fun use(x: Any, url: String) {
    Plain()
    K(5)
    K("s")
    K(x)
    Builder()
    Req(url)
    Req(x)
    V(1)
    V("s")
    Handler { 1 }
    Outer.Nested(2)
    Builder().build()
}
"""

#: The line of each call in ``use``, by the text that starts it.
_LINE = {
    call: next(
        number for number, text in enumerate(_SHAPES.splitlines(), 1)
        if number > _SHAPES.splitlines().index("fun use(x: Any, url: String) {")
        and text.strip().startswith(call)
    )
    for call in (
        "Plain()", "K(5)", 'K("s")', "K(x)", "Builder()", "Req(url)", "Req(x)", "V(1)",
        'V("s")', "Handler", "Outer.Nested(2)", "Builder().build()",
    )
}


def _linked(tmp_path: Path, source: str | dict[str, str]) -> tuple[dict[str, Symbol], list[Edge]]:
    """The Kotlin analyzer, then the containment linker and the
    inherited-calls pass over what it emitted, in their registered order.
    ``source`` is ``A.kt``'s text, or the text of each file by its path."""
    for rel, text in ({"A.kt": source} if isinstance(source, str) else source).items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    result = analyze_kotlin(tmp_path)
    edges = list(result.edges)
    for link in (link_containment, link_inherited_calls):
        edges += link(LinkerContext(
            repo_root=tmp_path, symbols=result.symbols, edges=edges,
            import_scopes=result.import_scopes,
        )).edges
    return {s.id: s for s in result.symbols}, edges


def _drawn(symbols: dict[str, Symbol], edges: list[Edge], caller: str, line: int) -> list[tuple]:
    """``(edge type, target name, target signature)`` of every resolved
    call-family edge the caller has at ``line``."""
    return sorted(
        (e.edge_type, symbols[e.dst].name, symbols[e.dst].signature or "")
        for e in edges
        if e.is_resolved and e.edge_type in ("calls", "instantiates")
        and e.dst in symbols and symbols[e.src].name == caller and e.line == line
    )


def test_a_construction_is_instantiates_and_reaches_the_constructor_it_selects(
    tmp_path: Path,
) -> None:
    symbols, edges = _linked(tmp_path, _SHAPES)
    at = lambda call: _drawn(symbols, edges, "use", _LINE[call])  # noqa: E731
    # The review's K1: primary ``(a: Int)`` beside ``constructor(s: String)``;
    # the stated type decides, never the count alone.
    assert at("K(5)") == [("calls", "K.constructor", "(a: Int)"), ("instantiates", "K", "")]
    assert at('K("s")') == [
        ("calls", "K.constructor", "(s: String)"), ("instantiates", "K", ""),
    ]
    # The count alone: one constructor of a class with no primary takes none.
    assert at("Builder()") == [("calls", "Builder.constructor", "()"), ("instantiates", "Builder", "")]
    # A nested class, written qualified, is constructed too.
    assert at("Outer.Nested(2)") == [
        ("calls", "Nested.constructor", "(q: Int)"), ("instantiates", "Nested", ""),
    ]
    # Control: the call is no longer drawn as ``calls`` to the class.
    assert not [e for e in edges if e.is_resolved and e.edge_type == "calls"
                and symbols.get(e.dst, None) is not None and symbols[e.dst].kind == "class"]


def test_what_chooses_nothing_leaves_the_type_edge_alone(tmp_path: Path) -> None:
    symbols, edges = _linked(tmp_path, _SHAPES)
    at = lambda call: _drawn(symbols, edges, "use", _LINE[call])  # noqa: E731
    # A class that writes no constructor: Kotlin's synthesized one runs.
    assert at("Plain()") == [("instantiates", "Plain", "")]
    # Both constructors take one argument and the type of ``x`` is not known.
    assert at("K(x)") == [("instantiates", "K", "")]
    assert at("Req(x)") == [("instantiates", "Req", "")]
    # Control: where the stated type decides, the constructor is reached.
    assert at("Req(url)") == [
        ("calls", "Req.constructor", "(url: String, method: String)"), ("instantiates", "Req", ""),
    ]


def test_a_companion_invoke_is_a_candidate_beside_the_constructors(tmp_path: Path) -> None:
    """``V("s")`` runs the companion's ``operator fun invoke(s: String)``, not
    a constructor: nothing is chosen. ``V(1)``: the invoke cannot take an
    ``Int``, and the primary constructor is chosen."""
    symbols, edges = _linked(tmp_path, _SHAPES)
    assert _drawn(symbols, edges, "use", _LINE['V("s")']) == [("instantiates", "V", "")]
    assert _drawn(symbols, edges, "use", _LINE["V(1)"]) == [
        ("calls", "V.constructor", "(a: Int)"), ("instantiates", "V", ""),
    ]


def test_an_instance_invoke_competes_too_for_the_map_does_not_tell_it_apart(
    tmp_path: Path,
) -> None:
    """The use-case idiom ``class GetUser2(repo: Any) { operator fun
    invoke(id: String) }``: Kotlin never runs an instance ``invoke`` for
    ``GetUser2(..)``, but its symbol is the companion one's twin (same name,
    kind, modifiers and ``contains`` parent), so it competes: with the
    argument's type unknown the call ties and draws the type edge alone (the
    review's k6), a constructor edge lost, never a wrong one drawn."""
    source = (
        "package p\n\nclass Repo2 { val r: Any = 1 }\n\n"
        "class GetUser2(private val repo: Any) {\n    operator fun invoke(id: String): String = id\n}\n\n"
        "class Plain2(private val repo: Any)\n\n"
        "fun useCase2(h: Repo2) {\n    GetUser2(h.r)\n    Plain2(h.r)\n}\n"
    )
    symbols, edges = _linked(tmp_path, source)
    assert _drawn(symbols, edges, "useCase2", 12) == [("instantiates", "GetUser2", "")]
    invoke, = [s for s in symbols.values() if s.name == "GetUser2.invoke"]
    companion_twin = _linked(tmp_path / "twin", source.replace(
        "    operator fun invoke", "    companion object {\n        operator fun invoke",
    ).replace("= id\n}", "= id\n    }\n}"))[0]
    twin, = [s for s in companion_twin.values() if s.name == "GetUser2.invoke"]
    assert (invoke.kind, invoke.qualified_name, invoke.modifiers) == (
        twin.kind, twin.qualified_name, twin.modifiers,
    )
    # Control: the same class without the invoke reaches its constructor.
    assert _drawn(symbols, edges, "useCase2", 13) == [
        ("calls", "Plain2.constructor", "(repo: Any)"), ("instantiates", "Plain2", ""),
    ]


def test_a_lone_constructor_the_stated_types_rule_out_is_not_chosen(tmp_path: Path) -> None:
    """``Bar("s")`` where ``Bar(x: Int)`` is the one constructor taking one
    argument, and an extension ``operator fun Bar.Companion.invoke(s:
    String)`` in another file is what runs: the stated ``String`` is a
    definite mismatch for ``Int``, so no constructor is chosen though the
    count leaves one (the review's k13)."""
    symbols, edges = _linked(tmp_path, {
        "a/Bar.kt": "package a\n\nclass Bar(val x: Int) {\n    companion object\n}\n",
        "a/BarExt.kt": "package a\n\noperator fun Bar.Companion.invoke(s: String): Bar = Bar(s.length)\n",
        "b/Use.kt": (
            "package b\n\nimport a.Bar\nimport a.invoke\n\nfun useBar(n: Int) {\n    Bar(\"s\")\n"
            "    Bar(n)\n    Bar(n.plus(1))\n}\n"
        ),
    })
    assert _drawn(symbols, edges, "useBar", 7) == [("instantiates", "Bar", "")]
    # Control: a stated ``Int`` fits, and an argument of no stated type is
    # never a mismatch: the one constructor is chosen.
    assert _drawn(symbols, edges, "useBar", 8) == [
        ("calls", "Bar.constructor", "(x: Int)"), ("instantiates", "Bar", ""),
    ]
    assert _drawn(symbols, edges, "useBar", 9) == [
        ("calls", "Bar.constructor", "(x: Int)"), ("instantiates", "Bar", ""),
    ]


def test_a_trailing_lambda_counts_and_is_judged(tmp_path: Path) -> None:
    """A trailing lambda is an argument: ``L(1) { }`` takes the constructor
    whose last parameter is a function, ``L5(1) { }`` none (its two-argument
    constructor takes a ``String``, which a lambda is not; the source does not
    compile)."""
    symbols, edges = _linked(tmp_path, (
        "package p\n\nclass L(a: Int, f: () -> Unit) {\n    constructor(a: Int, b: Int) : this(a, {})\n}\n\n"
        "class L5(a: Int) {\n    constructor(a: Int, b: String) : this(a)\n}\n\n"
        "fun useLambda() {\n    L(1) { }\n    L5(1) { }\n    L5(1)\n}\n"
    ))
    assert _drawn(symbols, edges, "useLambda", 12) == [
        ("calls", "L.constructor", "(a: Int, f: () -> Unit)"), ("instantiates", "L", ""),
    ]
    assert _drawn(symbols, edges, "useLambda", 13) == [("instantiates", "L5", "")]
    # Control: one argument, the primary.
    assert _drawn(symbols, edges, "useLambda", 14) == [
        ("calls", "L5.constructor", "(a: Int)"), ("instantiates", "L5", ""),
    ]


def test_a_call_bound_to_an_interface_stays_a_call(tmp_path: Path) -> None:
    """``Handler { 1 }`` is a SAM conversion of a ``fun interface``: no
    constructor runs, and the edge stays ``calls``."""
    symbols, edges = _linked(tmp_path, _SHAPES)
    assert _drawn(symbols, edges, "use", _LINE["Handler"]) == [("calls", "Handler", "")]


def test_every_site_of_one_pair_is_drawn_with_its_own_choice(tmp_path: Path) -> None:
    """``K(5)``, ``K("s")`` and ``K(x)`` in one caller: one (caller, class)
    pair, three sites, and each site draws the constructor IT selects (or
    none), never the first site's choice for all of them; the type edge is
    drawn at every line."""
    symbols, edges = _linked(tmp_path, _SHAPES)

    def drawn_to(name: str) -> list[tuple[int, str]]:
        return sorted(
            (e.line, symbols[e.dst].signature or "") for e in edges
            if e.edge_type in ("calls", "instantiates") and e.is_resolved
            and symbols[e.dst].name == name and symbols[e.src].name == "use"
        )

    assert drawn_to("K.constructor") == [(_LINE["K(5)"], "(a: Int)"), (_LINE['K("s")'], "(s: String)")]
    assert drawn_to("K") == [(_LINE["K(5)"], ""), (_LINE['K("s")'], ""), (_LINE["K(x)"], "")]


def test_a_receiver_made_by_a_construction_is_typed_by_it(tmp_path: Path) -> None:
    """``Builder().build()``: the receiver is what the construction made,
    read off its type edge, never the marked ``calls`` edge to the
    constructor it ran."""
    symbols, edges = _linked(tmp_path, _SHAPES)
    drawn = _drawn(symbols, edges, "use", _LINE["Builder().build()"])
    assert ("calls", "Builder.build", "(): Req") in drawn
    assert ("instantiates", "Builder", "") in drawn
    # Control: the constructor the construction ran is drawn, and is no receiver.
    assert ("calls", "Builder.constructor", "()") in drawn


def test_a_function_named_like_the_class_keeps_the_answer_it_had(tmp_path: Path) -> None:
    """A function and a class of one name both visible: where the function
    takes the count, the name is bound to the function, as before this, and
    nothing is constructed (``_declaration_named`` compares the function's
    arity with a class's unknown one; the constructors are not compared:
    filed, not built here). Where only the class takes it, a construction."""
    symbols, edges = _linked(tmp_path, (
        "package p\n\nclass Foo(a: Int)\n\nfun Foo(s: String): Foo = Foo(s.length)\n\n"
        "fun use() {\n    Foo(1)\n    Foo(1, 2)\n}\n"
    ))
    assert _drawn(symbols, edges, "use", 8) == [("calls", "Foo", "(s: String): Foo")]
    # Control: two arguments, which the function cannot take.
    assert _drawn(symbols, edges, "use", 9) == [("instantiates", "Foo", "")]


def _decl(kind: str, language: str, name: str, path: str, *, lines: tuple[int, int] = (1, 9)) -> Symbol:
    return Symbol(
        id=f"{language}:{path}:{lines[0]}-{lines[1]}:{name}:{kind}", name=name, kind=kind,
        language=language, path=path, qualified_name=f"app.{name}",
        span=Span(start_line=lines[0], end_line=lines[1], start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
    )


def test_a_scala_construction_written_as_a_call_does_not_move() -> None:
    """Only a language listed as constructing by a call is re-typed: a Scala
    ``Foo(x)`` (a case class's ``apply``) stays ``calls`` to the type; a
    Swift ``Foo(..)`` is a construction too (``test_swift_constructions``)."""
    for language, kind, path, drawn in (
        ("scala", "class", "app/Foo.scala", "calls"),
        ("swift", "struct", "App/Foo.swift", "instantiates"),
    ):
        own = _decl(kind, language, "Foo", path)
        caller = _decl("function", language, "run", path.replace("Foo", "Run"), lines=(10, 20))
        stub = make_unresolved_edge(language, caller.id, "Foo", 12, "test-pass", "test-run")
        ctx = LinkerContext(
            repo_root=Path("/"), symbols=[own, caller], edges=[stub],
            import_scopes={caller.path: ImportScope(own_namespace="app")},
        )
        (edge,) = link_inherited_calls(ctx).edges
        assert (edge.dst, edge.edge_type) == (own.id, drawn)
    # Control: the same shape in Kotlin is a construction.
    own = _decl("class", "kotlin", "Foo", "app/Foo.kt")
    caller = _decl("function", "kotlin", "run", "app/Run.kt", lines=(10, 20))
    stub = make_unresolved_edge("kotlin", caller.id, "Foo", 12, "test-pass", "test-run")
    ctx = LinkerContext(
        repo_root=Path("/"), symbols=[own, caller], edges=[stub],
        import_scopes={caller.path: ImportScope(own_namespace="app")},
    )
    (edge,) = link_inherited_calls(ctx).edges
    assert (edge.dst, edge.edge_type) == (own.id, "instantiates")


def test_what_a_bare_kotlin_call_constructs() -> None:
    """Kotlin chooses (``_CHOSEN_INITIALIZER_LANGUAGES``); a call of a
    Kotlin class's name constructs it."""
    assert "kotlin" in _CHOSEN_INITIALIZER_LANGUAGES
    plain = _decl("class", "kotlin", "Plain", "app/Plain.kt")
    # What a bare call constructs: a Kotlin class, not an interface, not a Scala class.
    assert constructed_by_a_call(plain, "kotlin")
    assert not constructed_by_a_call(_decl("interface", "kotlin", "I", "app/I.kt"), "kotlin")
    assert not constructed_by_a_call(_decl("class", "scala", "S", "app/S.scala"), "scala")
    # A call written in another language than the type's constructs nothing here.
    assert not constructed_by_a_call(plain, "java")


def test_a_constructor_pair_already_held_by_a_call_is_not_drawn_again(tmp_path: Path) -> None:
    """A (caller, constructor) pair another producer already holds as
    ``calls`` (a backend's reference to the constructor) gets no second
    record: the stub is stated as consumed instead. The type edge is drawn."""
    (tmp_path / "A.kt").write_text("package p\n\nclass B(a: Int)\n\nfun use() {\n    B(1)\n}\n")
    result = analyze_kotlin(tmp_path)
    edges = list(result.edges)
    edges += link_containment(LinkerContext(
        repo_root=tmp_path, symbols=result.symbols, edges=edges, import_scopes=result.import_scopes,
    )).edges
    by_name = {s.name: s for s in result.symbols}
    held = Edge.create(
        src=by_name["use"].id, dst=by_name["B.constructor"].id, edge_type="calls", line=6,
        origin="backend", origin_run_id="r", evidence_type="ast_call", is_resolved=True,
    )
    linked = link_inherited_calls(LinkerContext(
        repo_root=tmp_path, symbols=result.symbols, edges=[*edges, held],
        import_scopes=result.import_scopes,
    ))
    drawn = sorted((e.edge_type, e.dst) for e in linked.edges)
    assert drawn == [("instantiates", by_name["B"].id)]
    assert [target for _stub, target in linked.consumed] == [by_name["B.constructor"].id]
    # Control: without the held edge the constructor edge is drawn.
    alone = link_inherited_calls(LinkerContext(
        repo_root=tmp_path, symbols=result.symbols, edges=edges, import_scopes=result.import_scopes,
    ))
    assert sorted(e.dst for e in alone.edges) == sorted([by_name["B"].id, by_name["B.constructor"].id])


def test_a_type_pair_already_held_by_a_call_is_not_drawn_again(tmp_path: Path) -> None:
    """One pair, one record: a (caller, class) pair the run already holds as
    ``calls`` gets no ``instantiates`` edge beside it, and the stub is stated
    as consumed against it."""
    (tmp_path / "A.kt").write_text("package p\n\nclass B\n\nfun use() {\n    B()\n}\n")
    result = analyze_kotlin(tmp_path)
    by_name = {s.name: s for s in result.symbols}
    held = Edge.create(
        src=by_name["use"].id, dst=by_name["B"].id, edge_type="calls", line=6,
        origin="backend", origin_run_id="r", evidence_type="ast_call", is_resolved=True,
    )
    linked = link_inherited_calls(LinkerContext(
        repo_root=tmp_path, symbols=result.symbols, edges=[*result.edges, held],
        import_scopes=result.import_scopes,
    ))
    assert linked.edges == []
    assert [target for _stub, target in linked.consumed] == [by_name["B"].id]
    # Control: without it the construction is drawn.
    alone = link_inherited_calls(LinkerContext(
        repo_root=tmp_path, symbols=result.symbols, edges=list(result.edges),
        import_scopes=result.import_scopes,
    ))
    assert [(e.edge_type, e.dst) for e in alone.edges] == [("instantiates", by_name["B"].id)]


def test_a_constructor_contained_from_outside_the_type_is_no_candidate(tmp_path: Path) -> None:
    """A ``contains`` edge to a constructor outside the type's span (the
    containment linker roots a member of another file at the first namesake
    of its owner) does not make it a candidate."""
    (tmp_path / "A.kt").write_text("package p\n\nclass B\n\nfun use() {\n    B(1)\n}\n")
    (tmp_path / "Z.kt").write_text("package p\n\nclass Other(a: Int)\n")
    result = analyze_kotlin(tmp_path)
    by_name = {s.name: s for s in result.symbols}
    stray = Edge.create(
        src=by_name["B"].id, dst=by_name["Other.constructor"].id, edge_type="contains", line=3,
        origin="containment", origin_run_id="r", evidence_type="naming_convention", is_resolved=True,
    )
    linked = link_inherited_calls(LinkerContext(
        repo_root=tmp_path, symbols=result.symbols, edges=[*result.edges, stray],
        import_scopes=result.import_scopes,
    ))
    assert [(e.edge_type, e.dst) for e in linked.edges] == [("instantiates", by_name["B"].id)]
    # Control: the same constructor contained from inside the span is chosen.
    inside = Edge.create(
        src=by_name["Other"].id, dst=by_name["Other.constructor"].id, edge_type="contains", line=3,
        origin="containment", origin_run_id="r", evidence_type="naming_convention", is_resolved=True,
    )
    use = by_name["use"]
    stub = make_unresolved_edge("kotlin", use.id, "Other", 6, "test-pass", "test-run", argument_count=1)
    linked = link_inherited_calls(LinkerContext(
        repo_root=tmp_path, symbols=result.symbols, edges=[stub, inside],
        import_scopes=result.import_scopes,
    ))
    assert sorted(e.dst for e in linked.edges) == sorted([by_name["Other"].id, by_name["Other.constructor"].id])


def test_a_constructor_outside_the_type_in_the_same_file_is_no_candidate(tmp_path: Path) -> None:
    """The span rule, not the path: a ``contains`` edge from ``B`` to a
    constructor of the SAME file that lies outside ``B``'s span (another
    class's) does not make it a candidate of ``B``."""
    (tmp_path / "A.kt").write_text(
        "package p\n\nclass B\n\nclass Other(a: Int)\n\nfun use() {\n    B(1)\n}\n"
    )
    result = analyze_kotlin(tmp_path)
    by_name = {s.name: s for s in result.symbols}
    assert by_name["B"].path == by_name["Other.constructor"].path

    def contained(owner: str) -> Edge:
        return Edge.create(
            src=by_name[owner].id, dst=by_name["Other.constructor"].id, edge_type="contains",
            line=5, origin="containment", origin_run_id="r", evidence_type="naming_convention",
            is_resolved=True,
        )

    linked = link_inherited_calls(LinkerContext(
        repo_root=tmp_path, symbols=result.symbols, edges=[*result.edges, contained("B")],
        import_scopes=result.import_scopes,
    ))
    assert [(e.edge_type, e.dst) for e in linked.edges if e.line == 8] == [("instantiates", by_name["B"].id)]
    # Control: the constructor contained by its own class, inside the span,
    # is chosen for ``Other(1)`` at the same site.
    stub = make_unresolved_edge("kotlin", by_name["use"].id, "Other", 8, "test-pass", "test-run", argument_count=1)
    linked = link_inherited_calls(LinkerContext(
        repo_root=tmp_path, symbols=result.symbols, edges=[stub, contained("Other")],
        import_scopes=result.import_scopes,
    ))
    assert sorted(e.dst for e in linked.edges) == sorted([by_name["Other"].id, by_name["Other.constructor"].id])


def test_named_arguments_choose_the_constructor_that_has_those_names(tmp_path: Path) -> None:
    """Named arguments select by name, not by position: ``M(a = 1, b = "x")``
    can only be ``constructor(b: String, a: Int)`` (the primary has no
    ``b``), ``N(b = "q")`` only ``constructor(b: String)``, and ``N(c = 1)``
    only the primary ``(a: Int = 0, c: Int = 0)``."""
    symbols, edges = _linked(tmp_path, (
        "package p\n\n"
        "class M(a: Int, z: String = \"\") {\n    constructor(b: String, a: Int) : this(a, b)\n}\n\n"
        "class N(a: Int = 0, c: Int = 0) {\n    constructor(b: String) : this(0)\n}\n\n"
        "fun useNamed() {\n    M(a = 1, b = \"x\")\n    N(b = \"q\")\n    N(c = 1)\n}\n"
    ))
    at = lambda line: _drawn(symbols, edges, "useNamed", line)  # noqa: E731
    assert at(12) == [("calls", "M.constructor", "(b: String, a: Int)"), ("instantiates", "M", "")]
    assert at(13) == [("calls", "N.constructor", "(b: String)"), ("instantiates", "N", "")]
    assert at(14) == [("calls", "N.constructor", "(a: Int, c: Int)"), ("instantiates", "N", "")]


def test_a_call_stub_answered_by_a_construction_is_demoted() -> None:
    """finalize marks a stub a pass said it answered against the edge held
    for its pair: for a ``calls`` stub of a construction that edge is
    ``instantiates``."""
    (granted,) = [_resolve_linker_pass_id(lk) for lk in get_all_linkers() if lk.name == "inherited-calls-linker"]
    stub = make_unresolved_edge("kotlin", "kotlin:a.kt:1-9:use:function", "B", 3, "test-pass", "test-run")
    stub.meta = {**(stub.meta or {}), "answered_lines": {granted: [[3, "kotlin:a.kt:1-9:use:function", "kotlin:b.kt:1-2:B:class", None]]}}
    held = Edge.create(
        src="kotlin:a.kt:1-9:use:function", dst="kotlin:b.kt:1-2:B:class", edge_type="instantiates",
        line=3, origin="p", origin_run_id="r", evidence_type="ast_new", is_resolved=True,
    )
    assert _demote_stubs_a_pass_answered([stub, held], BUILTIN_POLICY) == (1, [])
    assert stub.meta["superseded_by"] == held.id
    # Control: an edge of no call family type answers nothing.
    other = make_unresolved_edge("kotlin", "kotlin:a.kt:1-9:use:function", "B", 3, "test-pass", "test-run")
    other.meta = {**(other.meta or {}), "answered_lines": {granted: [[3, "kotlin:a.kt:1-9:use:function", "kotlin:b.kt:1-2:B:class", None]]}}
    refs = Edge.create(
        src="kotlin:a.kt:1-9:use:function", dst="kotlin:b.kt:1-2:B:class", edge_type="references",
        line=3, origin="p", origin_run_id="r", evidence_type="ast_new", is_resolved=True,
    )
    assert _demote_stubs_a_pass_answered([other, refs], BUILTIN_POLICY) == (0, [])


def test_a_member_with_no_span_is_not_written_in_the_type() -> None:
    """A candidate must lie inside the type's span; a symbol with no span
    states no place and is not one."""
    outer = Span(start_line=1, end_line=9, start_col=0, end_col=1)
    assert not _within(None, outer)
    assert not _within(outer, None)
    # Control: a span inside is, one that ends after is not.
    assert _within(Span(start_line=1, end_line=1, start_col=7, end_col=15), outer)
    assert not _within(Span(start_line=5, end_line=10, start_col=0, end_col=1), outer)


def test_a_re_typed_construction_keeps_the_confidence_of_its_bind(tmp_path: Path) -> None:
    """The name bind of ``K(5)`` is as certain as it was when it was drawn
    ``calls``: the type edge and the constructor's ``calls`` edge keep the
    call's evidence (``ast_call``, 0.85).
    ``ast_new`` (0.95) is the evidence of a ``new``, which Kotlin does not
    write."""
    symbols, edges = _linked(tmp_path, _SHAPES)
    drawn = [
        e for e in edges
        if e.is_resolved and e.edge_type in ("calls", "instantiates") and e.line == _LINE["K(5)"]
        and symbols[e.src].name == "use"
    ]
    assert sorted(symbols[e.dst].name for e in drawn) == ["K", "K.constructor"]
    assert {(e.evidence_type, e.confidence) for e in drawn} == {("ast_call", 0.85)}
    # Control: a ``new`` (an ``instantiates`` stub) keeps ``ast_new``.
    own = _decl("class", "kotlin", "Foo", "app/Foo.kt")
    caller = _decl("function", "kotlin", "run", "app/Run.kt", lines=(10, 20))
    stub = make_unresolved_edge("kotlin", caller.id, "Foo", 12, "test-pass", "test-run", instantiates=True)
    (edge,) = link_inherited_calls(LinkerContext(
        repo_root=Path("/"), symbols=[own, caller], edges=[stub],
        import_scopes={caller.path: ImportScope(own_namespace="app")},
    )).edges
    assert (edge.edge_type, edge.evidence_type, edge.confidence) == ("instantiates", "ast_new", 0.95)
