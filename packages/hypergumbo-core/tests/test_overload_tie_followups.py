# SPDX-License-Identifier: AGPL-3.0-or-later
"""Three rules beside the tie rule (ADR-0064 ruling 4).

* ``candidates.of_one_callable``: a candidate list whose declarations all
  have ONE qualified name is a tie among the overloads of one callable.
* ``method_call_recovery`` does not guess a class for a stub an earlier
  linker left among the overloads of one callable: its receiver was typed.
  (Measured on okhttp: the four binds it made on such stubs were all wrong.)
* A type of a kind whose producer records no supertypes (Kotlin ``object``;
  ``argument_fit.LanguageTypes.kinds_without_bases``) has ancestors nothing
  can walk: it is not judged a mismatch for a type it may well be.

Each test has a control.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from hypergumbo_core.analyze.base import make_unresolved_edge
from hypergumbo_core.candidates import every_site_tied, of_one_callable, tied_callables
from hypergumbo_core.import_scope import ImportScope
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers.inherited_calls import link_inherited_calls
from hypergumbo_core.linkers.method_call_recovery import link_method_call_recovery
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_core.overload_arity import parameter_entry


def _sym(
    kind: str, name: str, path: str, lines: tuple[int, int], qualified: str,
    *, language: str = "kotlin", params: list[tuple[str, str]] | None = None, **meta: Any,
) -> Symbol:
    if params is not None:
        meta["parameters"] = [parameter_entry(n, t) for n, t in params]
    return Symbol(
        id=f"{language}:{path}:{lines[0]}-{lines[1]}:{name}:{kind}", name=name, kind=kind,
        language=language, path=path, qualified_name=qualified,
        span=Span(start_line=lines[0], end_line=lines[1], start_col=0, end_col=0),
        origin="test", origin_run_id="test-run", meta=meta or None,
    )


_NAMES: dict[str, str | None] = {
    "a": "lib.Jedis.set", "b": "lib.Jedis.set", "c": "other.Jedis.set", "d": None,
}


class TestOfOneCallable:
    NAMES = _NAMES

    def test_overloads_of_one_name(self) -> None:
        assert of_one_callable(["a", "b"], self.NAMES.get)

    def test_control_two_owners(self) -> None:
        assert not of_one_callable(["a", "c"], self.NAMES.get)

    def test_fewer_than_two_is_no_tie(self) -> None:
        assert not of_one_callable(["a"], self.NAMES.get)

    def test_a_declaration_with_no_qualified_name_is_not_known_to_be_one(self) -> None:
        assert not of_one_callable(["d", "d"], self.NAMES.get)
        assert not of_one_callable(["a", "d"], self.NAMES.get)

    def test_a_value_that_is_no_list_of_ids(self) -> None:
        assert not of_one_callable(None, self.NAMES.get)
        assert not of_one_callable([1, 2], self.NAMES.get)


class TestTiedCallables:
    """The callables a stub's lists leave its call tied among, every call
    site's list read."""

    def test_the_one_list_of_a_stub(self) -> None:
        assert tied_callables({"candidates": ["a", "b"]}, _NAMES.get) == {"lib.Jedis.set"}

    def test_each_call_sites_list(self) -> None:
        meta = {"candidates_values": [["a", "c"], None, ["a", "b"]]}
        assert tied_callables(meta, _NAMES.get) == {"lib.Jedis.set"}

    def test_control_no_list_of_one_callable(self) -> None:
        assert tied_callables({"candidates": ["a", "c"]}, _NAMES.get) == set()
        assert tied_callables({"candidates_values": [["a", "c"], None]}, _NAMES.get) == set()
        assert tied_callables({}, _NAMES.get) == set()
        assert tied_callables(None, _NAMES.get) == set()


class TestEverySiteTied:
    def test_the_one_list_and_every_sites_list(self) -> None:
        assert every_site_tied({"candidates": ["a", "b"]}, _NAMES.get)
        assert every_site_tied({"candidates_values": [["a", "b"], ["b", "a"]]}, _NAMES.get)

    def test_control_a_site_with_no_tie_or_no_list_at_all(self) -> None:
        assert not every_site_tied({"candidates_values": [["a", "b"], None]}, _NAMES.get)
        assert not every_site_tied({"candidates_values": [["a", "b"], ["a", "c"]]}, _NAMES.get)
        assert not every_site_tied({"candidates": ["a", "c"]}, _NAMES.get)
        assert not every_site_tied({}, _NAMES.get)
        assert not every_site_tied(None, _NAMES.get)
        assert not every_site_tied({"candidates_values": []}, _NAMES.get)


class TestTheRecoveryLinkerLeavesATieAlone:
    """``show`` constructs a ``Detail`` and calls ``load`` on a receiver
    nothing typed here; ``Detail`` has one ``load``."""

    CALLER = _sym("function", "show", "app/Main.kt", (1, 20), "app.show")
    DETAIL = _sym("class", "Detail", "app/Detail.kt", (1, 30), "app.Detail")
    LOAD = _sym("method", "Detail.load", "app/Detail.kt", (10, 20), "app.Detail.load", params=[])
    ONE = _sym("method", "Jedis.set", "lib/Jedis.kt", (3, 4), "lib.Jedis.set", params=[("k", "String")])
    TWO = _sym("method", "Jedis.set", "lib/Jedis.kt", (5, 6), "lib.Jedis.set", params=[("k", "Int")])
    ELSEWHERE = _sym("method", "Other.set", "lib/Other.kt", (5, 6), "lib.Other.set", params=[])

    def _recovered(self, **meta: Any) -> list[str]:
        stub = make_unresolved_edge(
            "kotlin", self.CALLER.id, "load", 6, "test-pass", "test-run", call_construct="method",
        )
        stub.meta = {**(stub.meta or {}), **meta}
        edges = [
            Edge.create(src=self.CALLER.id, dst=self.DETAIL.id, edge_type="calls", line=3,
                        origin="test", evidence_type="ast_call_direct", origin_run_id="test"),
            Edge.create(src=self.DETAIL.id, dst=self.LOAD.id, edge_type="contains", line=10,
                        origin="test", evidence_type="ast_call_direct", origin_run_id="test"),
            stub,
        ]
        result = link_method_call_recovery(LinkerContext(
            repo_root=Path("/"), edges=edges,
            symbols=[self.CALLER, self.DETAIL, self.LOAD, self.ONE, self.TWO, self.ELSEWHERE],
        ))
        return [edge.dst for edge in result.edges]

    def test_control_a_stub_with_no_candidates_is_guessed_at(self) -> None:
        assert self._recovered() == [self.LOAD.id]

    def test_a_stub_left_among_one_callables_overloads_is_not(self) -> None:
        assert self._recovered(candidates=[self.ONE.id, self.TWO.id]) == []

    def test_one_of_several_sites_left_so_is_enough(self) -> None:
        assert self._recovered(candidates_values=[None, [self.ONE.id, self.TWO.id]]) == []

    def test_control_candidates_of_different_owners_do_not_stop_it(self) -> None:
        assert self._recovered(candidates=[self.ONE.id, self.ELSEWHERE.id]) == [self.LOAD.id]


class TestATypeWhoseKindRecordsNoSupertypes:
    """``Builder.add(Interceptor)`` beside ``add((Chain) -> Response)``, called
    with ``Brotli``, which the source declares ``object Brotli : Interceptor``.
    The Kotlin producer records no supertypes for an ``object``."""

    @staticmethod
    def _answer(brotli_kind: str) -> tuple[list[str], list[tuple[str, list[str]]], dict[str, Symbol]]:
        lib = "lib/Http.kt"
        world = {
            "interceptor": _sym("interface", "Interceptor", lib, (1, 3), "lib.Interceptor"),
            "brotli": _sym(brotli_kind, "Brotli", lib, (5, 8), "lib.Brotli"),
            "builder": _sym("class", "Builder", lib, (10, 30), "lib.Builder"),
            "typed": _sym("method", "Builder.add", lib, (12, 13), "lib.Builder.add",
                          params=[("i", "Interceptor")]),
            "lambda": _sym("method", "Builder.add", lib, (15, 16), "lib.Builder.add",
                           params=[("block", "(Chain) -> Response")]),
            "run": _sym("function", "run", "app/App.kt", (2, 20), "app.run", params=[]),
        }
        caller = ImportScope(own_namespace="app")
        caller.add_named("lib", "Builder")
        caller.add_named("lib", "Brotli")
        stub = make_unresolved_edge(
            "kotlin", world["run"].id, "b.add", 5, "test-pass", "test-run",
            call_construct="method", receiver_type_hint="Builder", argument_count=1,
            arguments=[{"type": "Brotli"}],
        )
        result = link_inherited_calls(LinkerContext(
            repo_root=Path("/"), symbols=list(world.values()), edges=[stub],
            import_scopes={"app/App.kt": caller, lib: ImportScope(own_namespace="lib")},
        ))
        return [e.dst for e in result.edges if e.edge_type == "calls"], result.refused, world

    def test_an_object_is_not_judged_against_what_it_may_implement(self) -> None:
        calls, refused, world = self._answer("object")
        assert calls == []
        assert [sorted(ids) for _stub, ids in refused] == [
            sorted([world["typed"].id, world["lambda"].id]),
        ]

    def test_control_a_class_that_states_no_base_has_none(self) -> None:
        """A ``class`` records its supertypes, so one with none written is no
        ``Interceptor``: the typed overload is dropped and the other bound."""
        calls, refused, world = self._answer("class")
        assert calls == [world["lambda"].id] and refused == []
