# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/construction.py
"""A member the language runs on values of its type: the ``runs_with_type``
fact and what reads it.

A C++ destructor or operator, a Rust ``impl Drop`` / ``PartialEq`` / ``Debug``
method runs with no call expression naming it, so no call edge lands on it.
Each analyzer records how the language runs such a member as the symbol meta
key ``runs_with_type``, one of the four values of
``construction.RUNS_WITH_TYPE_VALUES``. The registry entry describes the key;
the value set has one home, the module that reads it.
"""
from __future__ import annotations

from typing import Any, Optional

from hypergumbo_core.axis_meta_keys import (
    AXIS_SYMBOL_META,
    DISCIPLINE_SINGLE_WRITER,
    find_meta_key,
)
from hypergumbo_core.construction import (
    RUNS_WITH_TYPE_VALUES,
    construction_calls,
    initializer_hops,
    runs_with_type_hops,
)
from hypergumbo_core.ir import Edge, Span, Symbol


class TestTheFactIsRegistered:
    def test_the_key_is_a_symbol_meta_key_with_one_writer_per_record(self) -> None:
        spec = find_meta_key("runs_with_type")
        assert spec is not None
        assert spec.axis == AXIS_SYMBOL_META
        assert spec.write_discipline == DISCIPLINE_SINGLE_WRITER
        assert "partition" in spec.discipline_note

    def test_the_value_set_is_the_contracts_four(self) -> None:
        assert RUNS_WITH_TYPE_VALUES == frozenset({
            "destructor", "operator", "conversion", "trait_impl",
        })

    def test_the_description_names_every_value_and_the_values_home(self) -> None:
        """The description states the values for a reader of the registry;
        the set the hop reads is ``RUNS_WITH_TYPE_VALUES``. A value added to
        one and not the other goes red here."""
        spec = find_meta_key("runs_with_type")
        assert spec is not None
        assert "RUNS_WITH_TYPE_VALUES" in spec.description
        for value in sorted(RUNS_WITH_TYPE_VALUES):
            assert f"'{value}'" in spec.description, value


# ----------------------------------------------------------------------
# The hop: a constructed type reaches each member the language runs on it.
# ----------------------------------------------------------------------

def _n(nid: str, kind: str, name: str, lang: str = "cpp",
       runs: Any = None) -> dict[str, Any]:
    node: dict[str, Any] = {"id": nid, "kind": kind, "name": name,
                            "language": lang, "path": "a.cc"}
    if runs is not None:
        node["meta"] = {"runs_with_type": runs}
    return node


def _e(src: str, dst: str, etype: str, line: Optional[int] = None) -> dict[str, Any]:
    return {"src": src, "dst": dst, "type": etype, "line": line}


def _cpp_type(owner: str = "S") -> list[dict[str, Any]]:
    """A C++ struct and five members: three carrying a value of the set, one
    with no fact, one with a value outside the set."""
    return [
        _n(owner, "struct", owner),
        _n(f"{owner}.dtor", "method", f"{owner}::~{owner}", runs="destructor"),
        _n(f"{owner}.eq", "method", f"{owner}::operator==", runs="operator"),
        _n(f"{owner}.conv", "method", f"{owner}::operator bool", runs="conversion"),
        _n(f"{owner}.run", "method", f"{owner}::run"),
        _n(f"{owner}.odd", "method", f"{owner}::odd", runs="finalizer"),
    ]


def _contains(owner: str = "S") -> list[dict[str, Any]]:
    return [_e(owner, f"{owner}.{m}", "contains")
            for m in ("dtor", "eq", "conv", "run", "odd")]


MAIN = _n("main", "function", "main")


class TestTheHop:
    def test_a_constructed_type_reaches_the_members_carrying_the_fact(self) -> None:
        nodes = [MAIN, *_cpp_type()]
        edges = [_e("main", "S", "instantiates", 3), *_contains()]
        assert runs_with_type_hops(nodes, edges) == [
            ("S", "S.conv"), ("S", "S.dtor"), ("S", "S.eq"),
        ]

    def test_a_type_nothing_constructs_reaches_nothing(self) -> None:
        """CONTROL, the other half of the conjunction: the destructor of a
        type nothing constructs does not run."""
        nodes = [MAIN, *_cpp_type()]
        assert runs_with_type_hops(nodes, _contains()) == []

    def test_only_the_constructed_type_of_two_reaches_its_members(self) -> None:
        nodes = [MAIN, *_cpp_type("S"), *_cpp_type("T")]
        edges = [_e("main", "S", "instantiates", 3), *_contains("S"), *_contains("T")]
        assert {owner for owner, _ in runs_with_type_hops(nodes, edges)} == {"S"}

    def test_trait_impl_is_a_value_of_the_set(self) -> None:
        nodes = [
            _n("main", "function", "main", "rust"),
            _n("P", "struct", "P", "rust"),
            _n("P.fmt", "method", "P::fmt", "rust", runs="trait_impl"),
        ]
        edges = [_e("main", "P", "instantiates", 3), _e("P", "P.fmt", "contains")]
        assert runs_with_type_hops(nodes, edges) == [("P", "P.fmt")]

    def test_a_value_that_is_not_a_string_confers_nothing(self) -> None:
        nodes = [MAIN, _n("S", "struct", "S"),
                 _n("S.x", "method", "S::x", runs=["destructor"])]
        edges = [_e("main", "S", "instantiates", 3), _e("S", "S.x", "contains")]
        assert runs_with_type_hops(nodes, edges) == []

    def test_a_contained_id_with_no_node_behind_it_is_skipped(self) -> None:
        nodes = [MAIN, _n("S", "struct", "S")]
        edges = [_e("main", "S", "instantiates", 3), _e("S", "S.gone", "contains")]
        assert runs_with_type_hops(nodes, edges) == []

    def test_a_kind_the_language_does_not_construct_reaches_nothing(self) -> None:
        """A ``struct`` is a construction target in C++ and Rust, not in
        Python, whose table keeps ``class`` alone."""
        nodes = [_n("main", "function", "main", "python"),
                 _n("S", "struct", "S", "python"),
                 _n("S.d", "method", "S.__del__", "python", runs="destructor")]
        edges = [_e("main", "S", "instantiates", 3), _e("S", "S.d", "contains")]
        assert runs_with_type_hops(nodes, edges) == []

    def test_the_symbol_and_edge_objects_read_as_the_dicts_do(self) -> None:
        def sym(node: dict[str, Any]) -> Symbol:
            return Symbol(id=node["id"], name=node["name"], kind=node["kind"],
                          language=node["language"], path=node["path"],
                          span=Span(1, 1, 0, 0), meta=node.get("meta"))

        def edge(e: dict[str, Any]) -> Edge:
            return Edge.create(src=e["src"], dst=e["dst"], edge_type=e["type"],
                               line=e["line"] or 0, origin="test",
                               origin_run_id="run")

        nodes = [MAIN, *_cpp_type()]
        edges = [_e("main", "S", "instantiates", 3), *_contains()]
        assert runs_with_type_hops(
            [sym(n) for n in nodes], [edge(e) for e in edges],
        ) == runs_with_type_hops(nodes, edges) != []


class TestRustTypesAreConstructionTargets:
    def _rust(self, kind: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        nodes = [
            _n("main", "function", "main", "rust"),
            _n("T", kind, "T", "rust"),
            _n("T.drop", "method", "T::drop", "rust", runs="destructor"),
            _n("T.new", "method", "T::new", "rust"),
        ]
        edges = [_e("main", "T", "instantiates", 7),
                 _e("T", "T.drop", "contains"), _e("T", "T.new", "contains")]
        return nodes, edges

    def test_a_struct_and_an_enum_reach_their_members(self) -> None:
        for kind in ("struct", "enum"):
            assert runs_with_type_hops(*self._rust(kind)) == [("T", "T.drop")], kind

    def test_a_trait_is_not_a_construction_target(self) -> None:
        assert runs_with_type_hops(*self._rust("trait")) == []

    def test_rust_has_no_initializer_so_the_initializer_pairs_stay_empty(self) -> None:
        """Rust constructs with a struct expression; ``T::new`` is an ordinary
        associated function (``is_initializer`` is false for every rust
        ``method``), so adding Rust's kinds as construction targets mints no
        ``(type, initializer)`` pair and no construction call."""
        nodes, edges = self._rust("struct")
        assert runs_with_type_hops(nodes, edges)  # reach: T is constructed
        assert initializer_hops(nodes, edges) == []
        assert construction_calls(nodes, edges) == []
