# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/scip/calls.py
"""An edge into a moniker several records of one Document share is resolved by position.

THE GAP (WI-pukar part 1). scip-python names a ``def`` nested in a method by
the class and the ``def`` alone, so ``TestGate.test_a`` and
``TestGate.test_b``, each defining a local ``fake``, give one Document two
records under ``m/TestGate#fake().``. :mod:`.index` places each at its own
Definition, but ``MonikerResolver`` found two local records, refused, and
the builders dropped every edge with that moniker at either end: the calls
``test_a -> fake`` / ``test_b -> fake`` and the references out of each
``fake`` (scip-python 0.6.6 on this fixture: 0 call edges, "edge
endpoint(s) dropped").

THE RULE. A source is its enclosing Definition, so its record is the one
placed there. A destination is the Definition the occurrence SEES by lexical
scope: a Definition's scope is the innermost other Definition containing it
(or the Document); the innermost scope containing the occurrence wins. Two
Definitions visible in one scope (a method defined twice in a class) stay
ambiguous: dropped and counted, never "the first".

The index below is the one scip-python 0.6.6 writes for the fixture (ranges
copied from its dump), run through the real pipeline: ``index`` makes the
Symbols, ``MonikerResolver`` resolves, ``calls`` and ``edges`` emit.
"""

from __future__ import annotations

from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_core.scip.calls import scip_index_to_call_edges
from hypergumbo_core.scip.edges import scip_index_to_edges
from hypergumbo_core.scip.index import scip_index_to_symbols
from hypergumbo_core.scip.resolve import MonikerResolver

_P = "scip-python python p1 0 m/"
DEF, REF = 1, 8

# class TestGate:
#     def test_a(self):
#         def fake(x):
#             return x
#         return fake(1)
#
#     def test_b(self):
#         def fake(y, z):
#             return y
#         return fake(2, 3)
_OCCURRENCES = [
    (DEF, [0, 6, 14], [0, 0, 9, 25], "TestGate#"),
    (DEF, [1, 8, 14], [1, 4, 4, 22], "TestGate#test_a()."),
    (DEF, [2, 12, 16], [2, 8, 3, 20], "TestGate#fake()."),
    (DEF, [2, 17, 18], [], "TestGate#fake().(x)"),
    (REF, [3, 19, 20], [], "TestGate#fake().(x)"),
    (REF, [4, 15, 19], [], "TestGate#fake()."),
    (DEF, [6, 8, 14], [6, 4, 9, 25], "TestGate#test_b()."),
    (DEF, [7, 12, 16], [7, 8, 8, 20], "TestGate#fake()."),
    (DEF, [7, 17, 18], [], "TestGate#fake().(y)"),
    (REF, [8, 19, 20], [], "TestGate#fake().(y)"),
    (REF, [9, 15, 19], [], "TestGate#fake()."),
]
_RECORDS = [
    "TestGate#", "TestGate#test_a().", "TestGate#fake().", "TestGate#fake().(x)",
    "TestGate#test_b().", "TestGate#fake().", "TestGate#fake().(y)",
]


_Occ = tuple[int, list[int], list[int], str]


def _index(extra: list[_Occ] | None = None, records: list[str] | None = None) -> scip_pb2.Index:
    occurrences = [
        scip_pb2.Occurrence(
            symbol=_P + sym, symbol_roles=role, range=rng, enclosing_range=enc,
        )
        for role, rng, enc, sym in [*_OCCURRENCES, *(extra or [])]
    ]
    symbols = [scip_pb2.SymbolInformation(symbol=_P + s) for s in [*_RECORDS, *(records or [])]]
    return scip_pb2.Index(documents=[scip_pb2.Document(
        language="python", relative_path="m.py", occurrences=occurrences, symbols=symbols,
    )])


def _edges(index: scip_pb2.Index) -> tuple[set[tuple[str, int, str, int]], MonikerResolver]:
    symbols = scip_index_to_symbols(index)
    by_id = {s.id: s for s in symbols}
    resolve = MonikerResolver(symbols)
    edges = scip_index_to_call_edges(index, resolve_symbol=resolve, run_id="t")
    pairs = {
        (by_id[e.src].name, by_id[e.src].span.start_line,
         by_id[e.dst].name, by_id[e.dst].span.start_line)
        for e in edges
    }
    return pairs, resolve


def test_calls_into_and_out_of_two_nested_defs_of_one_moniker_are_kept() -> None:
    symbols = scip_index_to_symbols(_index())
    fakes = sorted(s.span.start_line for s in symbols if s.name == "fake")
    # Reach: two records, one moniker, two nodes (index.py's placement).
    assert fakes == [3, 8]

    pairs, resolve = _edges(_index())

    assert ("test_a", 2, "fake", 3) in pairs
    assert ("test_b", 7, "fake", 8) in pairs
    # The source side: what each ``fake`` references is credited to it.
    assert ("fake", 3, "x", 3) in pairs
    assert ("fake", 8, "y", 8) in pairs
    # Never crossed: test_a's call does not land on test_b's fake.
    assert ("test_a", 2, "fake", 8) not in pairs
    assert ("test_b", 7, "fake", 3) not in pairs
    assert not resolve.ambiguous


def test_two_definitions_visible_in_one_scope_stay_ambiguous() -> None:
    """Control: ``def again`` twice in the class body, called from test_a.
    Both are visible there from one scope (the class), so nothing tells
    them apart: the call is dropped and counted, as before."""
    extra = [
        (DEF, [10, 8, 13], [10, 4, 11, 12], "TestGate#again()."),
        (DEF, [12, 8, 13], [12, 4, 13, 12], "TestGate#again()."),
        (REF, [4, 8, 13], [], "TestGate#again()."),
    ]
    index = _index(extra, records=["TestGate#again().", "TestGate#again()."])

    pairs, resolve = _edges(index)

    assert not any(dst == "again" for _src, _l, dst, _dl in pairs)
    assert resolve.ambiguous[_P + "TestGate#again()."] == 1
    # The positional calls beside it are unaffected.
    assert ("test_a", 2, "fake", 3) in pairs


def test_a_reference_neither_nested_def_can_see_stays_ambiguous() -> None:
    """Control: a ``fake`` occurrence in a function outside both methods
    (``other``, lines 11-12) is in neither method's scope: no visible
    Definition, so the call is dropped and counted."""
    extra = [
        (DEF, [10, 8, 13], [10, 4, 11, 25], "TestGate#other()."),
        (REF, [11, 15, 19], [], "TestGate#fake()."),
    ]
    pairs, resolve = _edges(_index(extra, records=["TestGate#other()."]))

    assert not any(src == "other" for src, _l, _d, _dl in pairs)
    assert resolve.ambiguous[_P + "TestGate#fake()."] == 1


def test_a_relationship_starts_at_the_record_it_belongs_to() -> None:
    """``edges.py``: the second ``fake`` record's relationship is sourced at
    the second ``fake`` node, not dropped."""
    index = _index()
    second = [s for s in index.documents[0].symbols if s.symbol.endswith("#fake().")][1]
    second.relationships.append(
        scip_pb2.Relationship(symbol=_P + "TestGate#test_b().", is_reference=True),
    )
    symbols = scip_index_to_symbols(index)
    by_id = {s.id: s for s in symbols}
    resolve = MonikerResolver(symbols)

    edges = scip_index_to_edges(index, resolve_symbol=resolve, run_id="t")

    assert [(by_id[e.src].name, by_id[e.src].span.start_line, by_id[e.dst].name)
            for e in edges] == [("fake", 8, "test_b")]
    assert not resolve.ambiguous
