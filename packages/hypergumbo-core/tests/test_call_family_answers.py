# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/inherited_calls.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/single_holder_name.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/method_call_recovery.py
"""A construction answers a call as a call does (the call family).

The readers of "what did this call draw" and "is this stub answered" read
the CALL FAMILY (``axis_meta_keys.call_family_edge_types``), not ``calls``
alone:

* what a producing call made (``inherited_calls._what_the_call_made``): the
  target of a ``calls`` edge, or of an ``instantiates`` edge to a type; the
  ``calls`` edge marked ``call_construct="constructor"`` to the initializer a
  construction selected, and an ``instantiates`` edge to an initializer, are
  code a construction ran, not what it made, and are not read;
* a stub some resolved edge of the call family names in ``derived_from`` is
  answered, and neither the name step (``single_holder_name``) nor the
  recovery (``method_call_recovery``) binds it a second time.

No producer draws a construction for a ``calls`` stub, or mints a producing
stub as ``instantiates``, today, so these fixtures are built by hand: the
edges and stubs are given to the linkers directly, and the producing call of
a receiver origin is made a construction stub where the pass mints it. Each
test has a control that differs by the one thing under test.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, ClassVar

import pytest

from hypergumbo_core.analyze.base import make_unresolved_edge
from hypergumbo_core.import_scope import MODULES_ARE_FILES, ImportScope
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers import inherited_calls
from hypergumbo_core.linkers.inherited_calls import (
    _carrying_the_construction_mark,
    _what_the_call_made,
    link_inherited_calls,
)
from hypergumbo_core.linkers.method_call_recovery import link_method_call_recovery
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_core.linkers.single_holder_name import link_single_holder_name
from hypergumbo_core.overload_arity import PARAMETERS_KEY, parameter_entry
from hypergumbo_core.receiver_origin import call_origin

PATH = "src/a.cpp"


def _symbol(kind: str, name: str, lines: tuple[int, int], *, language: str = "cpp",
            path: str = PATH, meta: dict[str, Any] | None = None) -> Symbol:
    return Symbol(
        id=f"{language}:{path}:{lines[0]}-{lines[1]}:{name}:{kind}", name=name, kind=kind,
        language=language, path=path, qualified_name=name,
        span=Span(start_line=lines[0], end_line=lines[1], start_col=0, end_col=0),
        origin="test", origin_run_id="test-run", meta=meta,
    )


def _edge(src: str, dst: str, edge_type: str, line: int, **facts: Any) -> Edge:
    return Edge.create(src=src, dst=dst, edge_type=edge_type, line=line, origin="test",
                       origin_run_id="test-run", **facts)


# ``A`` declares ``A()`` and ``A(int, int)`` and a method ``run()``; ``main``
# writes ``A().run()``.
A = _symbol("struct", "A", (1, 9))
A_NONE = _symbol("method", "A::A", (2, 2), meta={PARAMETERS_KEY: []})
A_TWO = _symbol("method", "A::A", (3, 3), meta={PARAMETERS_KEY: [
    parameter_entry("a", "int"), parameter_entry("b", "int"),
]})
A_RUN = _symbol("method", "A::run", (4, 4), meta={PARAMETERS_KEY: []})
MAIN = _symbol("function", "main", (20, 40))
CONTAINS = [_edge(A.id, member.id, "contains", member.span.start_line)
            for member in (A_NONE, A_TWO, A_RUN)]


class TestWhatTheCallMade:
    """``_what_the_call_made``: the drawn edges given directly."""

    TYPES: ClassVar[dict[str, Symbol]] = {A.id: A}

    def test_a_construction_made_its_type_not_its_initializer(self) -> None:
        """The pass's shape: the type edge, and the chosen initializer as a
        ``calls`` edge marked ``call_construct="constructor"``."""
        drawn = [
            _edge(MAIN.id, A.id, "instantiates", 21, is_resolved=True),
            _edge(MAIN.id, A_NONE.id, "calls", 21, is_resolved=True,
                  meta={"call_construct": "constructor"}),
        ]
        assert _what_the_call_made(drawn, self.TYPES) == {A.id}
        # Control: the same ``calls`` edge unmarked is a call of ``A()``.
        drawn[1] = _edge(MAIN.id, A_NONE.id, "calls", 21, is_resolved=True)
        assert _what_the_call_made(drawn, self.TYPES) == {A.id, A_NONE.id}

    def test_a_folded_site_that_constructs_is_not_what_was_made(self) -> None:
        """An edge standing for several sites states each one's construct
        (``call_construct_values``); a site that constructed is read so."""
        drawn = [
            _edge(MAIN.id, A.id, "instantiates", 21, is_resolved=True),
            _edge(MAIN.id, A_NONE.id, "calls", 21, is_resolved=True,
                  meta={"call_construct_values": [None, "constructor"]}),
        ]
        assert _what_the_call_made(drawn, self.TYPES) == {A.id}

    def test_an_initializer_drawn_instantiates_is_not_what_was_made(self) -> None:
        """The older shape some analyzers still draw: a second
        ``instantiates`` edge, to the initializer."""
        drawn = [
            _edge(MAIN.id, A.id, "instantiates", 21, is_resolved=True),
            _edge(MAIN.id, A_NONE.id, "instantiates", 21, is_resolved=True),
        ]
        assert _what_the_call_made(drawn, self.TYPES) == {A.id}

    def test_control_a_call_made_what_its_callee_is(self) -> None:
        drawn = [_edge(MAIN.id, A_RUN.id, "calls", 21, is_resolved=True)]
        assert _what_the_call_made(drawn, self.TYPES) == {A_RUN.id}

    def test_a_construction_of_an_interface_made_the_interface(self) -> None:
        """Java ``new Runnable() { .. }``, Scala ``new Trait { .. }``: the
        edge lands on an interface or a trait. The run's type index
        (``class_symbols``: every type-like kind, ``symbol_kinds.
        type_like_kind_names``) holds it, so it is what the construction
        made: a value of an anonymous subtype, whose members a call names
        are looked up on the interface. The pass draws no such edge for a
        producing call today (it mints the producing stub as ``calls``)."""
        runnable = _symbol("interface", "Runnable", (1, 3), language="java",
                           path="src/Runnable.java")
        drawn = [_edge(MAIN.id, runnable.id, "instantiates", 21, is_resolved=True)]
        assert _what_the_call_made(drawn, {runnable.id: runnable}) == {runnable.id}
        # Control: outside the type index, the same edge made nothing here.
        assert _what_the_call_made(drawn, self.TYPES) == set()

    def test_an_initializer_edge_alone_made_nothing_here(self) -> None:
        """The type edge stands for what was made; an initializer edge with
        no type edge beside it names code that ran, not a type."""
        drawn = [_edge(MAIN.id, A_NONE.id, "instantiates", 21, is_resolved=True)]
        assert _what_the_call_made(drawn, self.TYPES) == set()


class TestAReceiverProducedByAConstruction:
    """``A().run()`` with the producing call ``A()`` answered as a
    construction: the pass draws ``instantiates`` to ``A`` and a marked
    ``calls`` to ``A()`` (C++ chooses an initializer), and ``run`` is Site
    2's on ``A``. The pass
    mints a producing stub as ``calls`` today; the test mints it as
    ``instantiates``."""

    @staticmethod
    def _link(monkeypatch: pytest.MonkeyPatch, constructs: bool) -> list[Edge]:
        mint = inherited_calls.make_unresolved_edge

        def minting(*args: Any, **kwargs: Any) -> Edge:
            return mint(*args, **kwargs, instantiates=constructs)

        monkeypatch.setattr(inherited_calls, "make_unresolved_edge", minting)
        stub = make_unresolved_edge(
            "cpp", MAIN.id, "run", 21, "test-pass", "test-run", call_construct="method",
            argument_count=0, receiver_origin=call_origin("A", argument_count=0),
        )
        context = LinkerContext(
            repo_root=Path("/"), symbols=[A, A_NONE, A_TWO, A_RUN, MAIN],
            edges=[*CONTAINS, stub], import_scopes={PATH: ImportScope()},
        )
        return link_inherited_calls(context).edges

    def test_the_receiver_is_typed_from_the_type_edge(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        (edge,) = self._link(monkeypatch, constructs=True)
        assert (edge.dst, edge.edge_type, edge.resolved_by) == (
            A_RUN.id, "calls", "receiver_type",
        )

    def test_control_a_plain_call_named_a_struct_types_nothing(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """C++ does not let a bare call name a type: the same producing call
        as a ``calls`` stub resolves to nothing, and ``run`` stays open."""
        assert self._link(monkeypatch, constructs=False) == []


KOTLIN_FILE = "src/main.kt"


class TestAStubAnsweredByAConstruction:
    """A ``calls`` stub ``Foo(x)`` that an earlier linker answered with an
    ``instantiates`` edge (``derived_from`` names the stub), a shape no
    linker draws today."""

    @staticmethod
    def _answer(stub: Edge, target: Symbol) -> Edge:
        return _edge(stub.src, target.id, "instantiates", stub.line, is_resolved=True,
                     evidence_type="ast_new", derived_from=[stub.id, target.id],
                     resolved_by="same_module")

    def test_the_name_step_does_not_bind_it_again(self) -> None:
        holder = _symbol("method", "Queue.drain", (1, 5), language="typescript",
                         path="src/queue.ts")
        caller = _symbol("function", "run", (10, 20), language="typescript", path="src/main.ts")
        built = _symbol("class", "drain", (1, 30), language="typescript", path="src/b.ts")
        stub = make_unresolved_edge("typescript", caller.id, "drain", 12, "test-pass",
                                    "test-run", call_construct="method")

        def link(edges: list[Edge]) -> list[Edge]:
            return link_single_holder_name(LinkerContext(
                repo_root=Path("/"), symbols=[holder, caller, built], edges=edges,
                import_scopes={"src/main.ts": ImportScope(
                    module_kind=MODULES_ARE_FILES, library_names_screened=True,
                )},
            )).edges

        # Control: the stub unanswered is bound to the one holder of its name.
        (bound,) = link([stub])
        assert bound.dst == holder.id
        assert link([stub, self._answer(stub, built)]) == []

    def test_a_held_construction_pair_does_not_hold_the_call_pair(self) -> None:
        """The name step holds a (caller, callee) pair only by a ``calls``
        edge: an ``instantiates`` edge from the caller to the one holder, not
        naming the stub, leaves the stub to be bound. The fixture is built by
        hand; whether a producer draws this pair today was not checked."""
        holder = _symbol("method", "Queue.drain", (1, 5), language="typescript",
                         path="src/queue.ts")
        caller = _symbol("function", "run", (10, 20), language="typescript", path="src/main.ts")
        stub = make_unresolved_edge("typescript", caller.id, "drain", 12, "test-pass",
                                    "test-run", call_construct="method")

        def link(held: str) -> list[Edge]:
            return link_single_holder_name(LinkerContext(
                repo_root=Path("/"), symbols=[holder, caller],
                edges=[stub, _edge(caller.id, holder.id, held, 11, is_resolved=True)],
                import_scopes={"src/main.ts": ImportScope(
                    module_kind=MODULES_ARE_FILES, library_names_screened=True,
                )},
            )).edges

        (bound,) = link("instantiates")
        assert (bound.dst, bound.edge_type) == (holder.id, "calls")
        # Control: a ``calls`` edge of the same pair holds it.
        assert link("calls") == []

    def test_the_recovery_does_not_bind_it_again(self) -> None:
        main = _symbol("function", "main", (5, 9), language="kotlin", path=KOTLIN_FILE)
        runner = _symbol("class", "Runner", (1, 30), language="kotlin", path="src/runner.kt")
        run = _symbol("method", "Runner.run", (10, 20), language="kotlin", path="src/runner.kt")
        made = _symbol("class", "run", (1, 9), language="kotlin", path="src/run.kt")
        stub = _edge(main.id, "kotlin:external:0-0:run:unresolved", "calls", 7,
                     evidence_type="ast_method_unresolved")
        edges = [
            _edge(main.id, runner.id, "calls", 7, is_resolved=True),
            _edge(runner.id, run.id, "contains", 10),
            stub,
        ]
        symbols = [main, runner, run, made]
        # Control: unanswered, the class the caller constructs supplies ``run``.
        (recovered,) = link_method_call_recovery(LinkerContext(
            repo_root=Path("/"), symbols=symbols, edges=edges,
        )).edges
        assert recovered.dst == run.id
        assert link_method_call_recovery(LinkerContext(
            repo_root=Path("/"), symbols=symbols, edges=[*edges, self._answer(stub, made)],
        )).edges == []


def _answer(edge_type: str, dst: str, meta: dict[str, Any] | None = None) -> Edge:
    return Edge.create(
        src="ruby:m.rb:1-3:make:function", dst=dst, edge_type=edge_type, line=2,
        evidence_type="ast_call", meta=meta, origin="inherited-calls-v1", origin_run_id="uuid:test",
    )


def test_a_stub_marked_constructor_marks_its_calls_answer() -> None:
    """The pass answers a stub for a construction's initializer (Ruby's
    ``Child.new`` whose ``initialize`` ``Base`` declares) with the mark the
    analyzer's own edge would carry; an ``instantiates`` answer, and a
    ``calls`` answer that states its own call construct, are left as drawn."""
    stub = _answer("calls", "ruby:Child:0-0:initialize:unresolved",
                   {"call_construct": "constructor"})
    plain = _answer("calls", "ruby:b.rb:2-3:Base#initialize:method")
    stated = _answer("calls", "ruby:b.rb:5-6:Base#other:method", {"call_construct": "method"})
    made = _answer("instantiates", "ruby:b.rb:1-7:Base:class")
    drawn = _carrying_the_construction_mark(stub, [plain, stated, made])
    assert [(e.meta or {}).get("call_construct") for e in drawn] == [
        "constructor", "method", None,
    ]


def test_an_unmarked_stub_leaves_its_answer_unmarked() -> None:
    """Control: the stub of an ordinary call marks nothing."""
    stub = _answer("calls", "ruby:Child:0-0:initialize:unresolved", {"call_construct": "method"})
    plain = _answer("calls", "ruby:b.rb:2-3:Base#initialize:method")
    assert _carrying_the_construction_mark(stub, [plain])[0].meta is None

