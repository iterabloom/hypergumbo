# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the SCIP Occurrence-ref → Edge translator (WI-mafut, WI-kopav).

These tests drive
:func:`hypergumbo_core.scip.calls.scip_index_to_call_edges`, which
emits hypergumbo Edge objects for non-``Definition`` ``Occurrence``
entries in a SCIP Index. Each such occurrence is a reference site
(function call, variable read, field write, etc.); the edge goes from
the *enclosing* Definition symbol (the caller) to the occurrence's
target symbol.

Behavioural contract pinned here:

* Enclosure resolution is purely span-based. For each non-Definition
  Occurrence O in a Document, we look at all Definition Occurrences
  in the same Document and pick the *innermost* one whose EXTENT —
  ``enclosing_range`` when populated, else ``range`` — fully
  contains O's span. Innermost means: smallest span-area, with
  ``start <= O.start`` and ``end >= O.end``. Ties (equal-area)
  deterministically pick the first Definition in document order so
  results are reproducible without a sort key.
* Occurrences whose enclosing Definition cannot be found (top-level
  module statements, imports at module scope, occurrences before the
  first definition) are skipped silently. Attributing them to a
  phantom caller would introduce false edges.
* Edges are emitted with ``edge_type="calls"`` when the target's declared
  kind is callable and ``"references"`` otherwise (WI-zapuk),
  ``evidence_type="scip_occurrence_ref"``, ``origin="scip"``, and
  meta carrying the scip symbol strings and the role bitfield. A
  downstream linker can specialize to "calls" / "writes_to" / "imports"
  when it has enough target-kind context.
* Self-references (caller symbol == target symbol) are dropped as
  noise.
* ``resolve_symbol`` callable semantics match scip.edges: None for
  either endpoint drops the edge.
"""
from __future__ import annotations

import pytest

from hypergumbo_core.ir import Edge
from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_core.scip.calls import scip_index_to_call_edges


DEFINITION_ROLE = 0x01


def _raw(symbol: str, _document: str) -> str:
    """Identity resolver: the endpoint is the SCIP symbol string itself."""
    return symbol


def _sym(name: str) -> str:
    return f"scip-python pypi pkg 0.1.0 mod/{name}()."


def _doc_with(occurrences, symbols=None, *, path="mod.py"):
    return scip_pb2.Document(
        language="python",
        relative_path=path,
        occurrences=list(occurrences),
        symbols=list(symbols or []),
    )


def _idx(*docs):
    return scip_pb2.Index(documents=list(docs))


# ---------------------------------------------------------------------------
# Happy path: definition encloses a ref
# ---------------------------------------------------------------------------


def test_empty_index_emits_no_edges() -> None:
    assert scip_index_to_call_edges(scip_pb2.Index(), resolve_symbol=_raw, run_id="test") == []


def test_ref_inside_definition_emits_edge() -> None:
    caller = _sym("foo")
    callee = _sym("bar")
    doc = _doc_with(
        symbols=[
            scip_pb2.SymbolInformation(symbol=caller),
            scip_pb2.SymbolInformation(symbol=callee),
        ],
        occurrences=[
            # caller definition spans lines 0..20 (cols 0..0)
            scip_pb2.Occurrence(symbol=caller, symbol_roles=DEFINITION_ROLE, range=[0, 0, 20, 0]),
            # callee reference at line 5, cols 4..10 (single-line)
            scip_pb2.Occurrence(symbol=callee, symbol_roles=0, range=[5, 4, 10]),
            # callee definition elsewhere (outside caller)
            scip_pb2.Occurrence(symbol=callee, symbol_roles=DEFINITION_ROLE, range=[30, 0, 35, 0]),
        ],
    )
    [edge] = scip_index_to_call_edges(_idx(doc), resolve_symbol=_raw, run_id="test")
    assert isinstance(edge, Edge)
    assert edge.src == caller
    assert edge.dst == callee
    # No declared kind on ``bar``; its METHOD descriptor (``bar().``) says
    # callable, so the reference is a call site (WI-nanom).
    assert edge.edge_type == "calls"
    assert edge.origin == ["scip"]
    assert edge.evidence_type == "scip_occurrence_ref"
    assert edge.line == 6  # 5 + 1 (SCIP 0-index → hypergumbo 1-index)


def test_ref_outside_any_definition_is_dropped() -> None:
    # Top-level expression at line 0, but no definition encloses it.
    callee = _sym("bar")
    doc = _doc_with(
        symbols=[scip_pb2.SymbolInformation(symbol=callee)],
        occurrences=[
            scip_pb2.Occurrence(symbol=callee, symbol_roles=DEFINITION_ROLE, range=[30, 0, 35, 0]),
            scip_pb2.Occurrence(symbol=callee, symbol_roles=0, range=[1, 0, 5]),
        ],
    )
    assert scip_index_to_call_edges(_idx(doc), resolve_symbol=_raw, run_id="test") == []


def test_innermost_definition_wins_when_nested() -> None:
    outer = _sym("outer")
    inner = _sym("inner")
    callee = _sym("bar")
    doc = _doc_with(
        symbols=[
            scip_pb2.SymbolInformation(symbol=outer),
            scip_pb2.SymbolInformation(symbol=inner),
            scip_pb2.SymbolInformation(symbol=callee),
        ],
        occurrences=[
            # outer spans 0..50
            scip_pb2.Occurrence(symbol=outer, symbol_roles=DEFINITION_ROLE, range=[0, 0, 50, 0]),
            # inner spans 10..20 (nested inside outer)
            scip_pb2.Occurrence(symbol=inner, symbol_roles=DEFINITION_ROLE, range=[10, 0, 20, 0]),
            # ref at line 15 — innermost is inner, not outer
            scip_pb2.Occurrence(symbol=callee, symbol_roles=0, range=[15, 4, 8]),
        ],
    )
    [edge] = scip_index_to_call_edges(_idx(doc), resolve_symbol=_raw, run_id="test")
    assert edge.src == inner


def test_single_line_definition_and_ref() -> None:
    caller = _sym("oneliner")
    callee = _sym("bar")
    doc = _doc_with(
        symbols=[
            scip_pb2.SymbolInformation(symbol=caller),
            scip_pb2.SymbolInformation(symbol=callee),
        ],
        occurrences=[
            # Single-line definition (3-int range)
            scip_pb2.Occurrence(symbol=caller, symbol_roles=DEFINITION_ROLE, range=[10, 0, 40]),
            # Ref inside it, cols 5..8
            scip_pb2.Occurrence(symbol=callee, symbol_roles=0, range=[10, 5, 8]),
        ],
    )
    [edge] = scip_index_to_call_edges(_idx(doc), resolve_symbol=_raw, run_id="test")
    assert edge.src == caller


def test_definition_occurrence_itself_does_not_emit_edge() -> None:
    # A Definition occurrence is the *introduction* of a symbol, not a
    # reference. It must not generate an edge back to itself.
    caller = _sym("foo")
    doc = _doc_with(
        symbols=[scip_pb2.SymbolInformation(symbol=caller)],
        occurrences=[
            scip_pb2.Occurrence(symbol=caller, symbol_roles=DEFINITION_ROLE, range=[0, 0, 5, 0]),
        ],
    )
    assert scip_index_to_call_edges(_idx(doc), resolve_symbol=_raw, run_id="test") == []


def test_self_reference_is_dropped() -> None:
    # Foo references itself inside its own body — recursive call.
    # We drop self-edges because downstream slice / rank treats them as noise.
    foo = _sym("foo")
    doc = _doc_with(
        symbols=[scip_pb2.SymbolInformation(symbol=foo)],
        occurrences=[
            scip_pb2.Occurrence(symbol=foo, symbol_roles=DEFINITION_ROLE, range=[0, 0, 10, 0]),
            scip_pb2.Occurrence(symbol=foo, symbol_roles=0, range=[5, 4, 8]),
        ],
    )
    assert scip_index_to_call_edges(_idx(doc), resolve_symbol=_raw, run_id="test") == []


def test_tie_break_picks_first_definition_in_document_order() -> None:
    # Two definitions with the same span — pick the first.
    a = _sym("a")
    b = _sym("b")
    callee = _sym("target")
    doc = _doc_with(
        symbols=[
            scip_pb2.SymbolInformation(symbol=a),
            scip_pb2.SymbolInformation(symbol=b),
            scip_pb2.SymbolInformation(symbol=callee),
        ],
        occurrences=[
            scip_pb2.Occurrence(symbol=a, symbol_roles=DEFINITION_ROLE, range=[0, 0, 10, 0]),
            scip_pb2.Occurrence(symbol=b, symbol_roles=DEFINITION_ROLE, range=[0, 0, 10, 0]),
            scip_pb2.Occurrence(symbol=callee, symbol_roles=0, range=[5, 0, 4]),
        ],
    )
    [edge] = scip_index_to_call_edges(_idx(doc), resolve_symbol=_raw, run_id="test")
    assert edge.src == a


def test_multiple_refs_in_same_definition_emit_multiple_edges() -> None:
    caller = _sym("foo")
    x = _sym("x")
    y = _sym("y")
    doc = _doc_with(
        symbols=[
            scip_pb2.SymbolInformation(symbol=caller),
            scip_pb2.SymbolInformation(symbol=x),
            scip_pb2.SymbolInformation(symbol=y),
        ],
        occurrences=[
            scip_pb2.Occurrence(symbol=caller, symbol_roles=DEFINITION_ROLE, range=[0, 0, 20, 0]),
            scip_pb2.Occurrence(symbol=x, symbol_roles=0, range=[5, 0, 4]),
            scip_pb2.Occurrence(symbol=y, symbol_roles=0, range=[10, 0, 4]),
        ],
    )
    result = scip_index_to_call_edges(_idx(doc), resolve_symbol=_raw, run_id="test")
    dsts = sorted(e.dst for e in result)
    assert dsts == [x, y]


def test_multiple_documents_scoped_independently() -> None:
    caller = _sym("foo")
    callee = _sym("bar")
    doc_a = _doc_with(
        path="a.py",
        symbols=[scip_pb2.SymbolInformation(symbol=caller), scip_pb2.SymbolInformation(symbol=callee)],
        occurrences=[
            scip_pb2.Occurrence(symbol=caller, symbol_roles=DEFINITION_ROLE, range=[0, 0, 20, 0]),
            scip_pb2.Occurrence(symbol=callee, symbol_roles=0, range=[5, 0, 4]),
        ],
    )
    # Same callee reference but no caller definition in b.py → should drop.
    doc_b = _doc_with(
        path="b.py",
        symbols=[scip_pb2.SymbolInformation(symbol=callee)],
        occurrences=[
            scip_pb2.Occurrence(symbol=callee, symbol_roles=0, range=[5, 0, 4]),
        ],
    )
    result = scip_index_to_call_edges(_idx(doc_a, doc_b), resolve_symbol=_raw, run_id="test")
    assert len(result) == 1
    assert result[0].src == caller


# ---------------------------------------------------------------------------
# Resolver
# ---------------------------------------------------------------------------


def test_resolve_symbol_rewrites_endpoints() -> None:
    caller = _sym("foo")
    callee = _sym("bar")
    doc = _doc_with(
        symbols=[scip_pb2.SymbolInformation(symbol=caller), scip_pb2.SymbolInformation(symbol=callee)],
        occurrences=[
            scip_pb2.Occurrence(symbol=caller, symbol_roles=DEFINITION_ROLE, range=[0, 0, 20, 0]),
            scip_pb2.Occurrence(symbol=callee, symbol_roles=0, range=[5, 0, 4]),
        ],
    )
    mapping = {caller: "python:mod.py:1-21:foo:method",
               callee: "python:mod.py:30-35:bar:method"}
    seen: list[str] = []

    def resolve(s: str, document: str) -> "str | None":
        seen.append(document)
        return mapping.get(s)

    [edge] = scip_index_to_call_edges(_idx(doc), resolve_symbol=resolve, run_id="test")
    assert edge.src == mapping[caller]
    assert edge.dst == mapping[callee]
    # INV-sipod: both ends are read in the occurrence's Document.
    assert seen == [doc.relative_path] * 2


def test_resolve_symbol_none_for_either_endpoint_drops_edge() -> None:
    caller = _sym("foo")
    callee = _sym("bar")
    doc = _doc_with(
        symbols=[scip_pb2.SymbolInformation(symbol=caller), scip_pb2.SymbolInformation(symbol=callee)],
        occurrences=[
            scip_pb2.Occurrence(symbol=caller, symbol_roles=DEFINITION_ROLE, range=[0, 0, 20, 0]),
            scip_pb2.Occurrence(symbol=callee, symbol_roles=0, range=[5, 0, 4]),
        ],
    )
    # Resolve caller but not callee → drop
    assert scip_index_to_call_edges(
        _idx(doc),
        resolve_symbol=lambda s, _doc: "resolved" if s == caller else None,

        run_id="test",
    ) == []
    # Resolve callee but not caller → drop
    assert scip_index_to_call_edges(
        _idx(doc),
        resolve_symbol=lambda s, _doc: "resolved" if s == callee else None,

        run_id="test",
    ) == []


def test_the_external_arm_answers_for_a_destination_and_never_for_a_source() -> None:
    """WI-gisun: an edge starts at a node. ``resolve_external_dst`` stands in
    for a callee the node resolver did not answer for; a caller it did not
    answer for starts no edge, whatever the external arm would say."""
    caller = _sym("foo")
    callee = _sym("bar")
    doc = _doc_with(
        occurrences=[
            scip_pb2.Occurrence(symbol=caller, symbol_roles=DEFINITION_ROLE, range=[0, 0, 20, 0]),
            scip_pb2.Occurrence(symbol=callee, symbol_roles=0, range=[5, 0, 4]),
        ],
    )
    asked: list[str] = []

    def external(symbol: str) -> str:
        asked.append(symbol)
        return f"stub:{symbol}"

    [edge] = scip_index_to_call_edges(
        _idx(doc),
        resolve_symbol=lambda s, _doc: "caller-node" if s == caller else None,
        resolve_external_dst=external,
        run_id="test",
    )
    assert (edge.src, edge.dst) == ("caller-node", f"stub:{callee}")
    assert asked == [callee]
    asked.clear()
    assert scip_index_to_call_edges(
        _idx(doc),
        resolve_symbol=lambda s, _doc: "callee-node" if s == callee else None,
        resolve_external_dst=external,
        run_id="test",
    ) == []
    assert caller not in asked
    # A destination the node resolver answers for never reaches the external arm.
    [edge] = scip_index_to_call_edges(
        _idx(doc), resolve_symbol=_raw, resolve_external_dst=external, run_id="test",
    )
    assert edge.dst == callee and asked == []


# ---------------------------------------------------------------------------
# Evidence / provenance
# ---------------------------------------------------------------------------


def test_edge_meta_carries_scip_provenance() -> None:
    caller = _sym("foo")
    callee = _sym("bar")
    doc = _doc_with(
        symbols=[scip_pb2.SymbolInformation(symbol=caller), scip_pb2.SymbolInformation(symbol=callee)],
        occurrences=[
            scip_pb2.Occurrence(symbol=caller, symbol_roles=DEFINITION_ROLE, range=[0, 0, 20, 0]),
            scip_pb2.Occurrence(symbol=callee, symbol_roles=0x08, range=[5, 0, 4]),  # ReadAccess
        ],
    )
    [edge] = scip_index_to_call_edges(_idx(doc), resolve_symbol=_raw, run_id="test")
    assert edge.meta is not None
    assert edge.meta["scip_src_symbol"] == caller
    assert edge.meta["scip_dst_symbol"] == callee
    assert edge.meta["symbol_roles"] == 0x08


def test_definition_with_malformed_range_is_ignored() -> None:
    # Definition occurrence with an out-of-spec range length must not
    # crash the walker or become a phantom enclosing symbol for refs
    # elsewhere in the document.
    caller = _sym("foo")
    callee = _sym("bar")
    doc = _doc_with(
        symbols=[scip_pb2.SymbolInformation(symbol=caller), scip_pb2.SymbolInformation(symbol=callee)],
        occurrences=[
            # Valid definition
            scip_pb2.Occurrence(symbol=caller, symbol_roles=DEFINITION_ROLE, range=[0, 0, 20, 0]),
            # Malformed definition — skipped during def-list construction
            scip_pb2.Occurrence(symbol=_sym("broken"), symbol_roles=DEFINITION_ROLE, range=[0, 1]),
            # Ref that falls inside the valid caller
            scip_pb2.Occurrence(symbol=callee, symbol_roles=0, range=[5, 0, 4]),
        ],
    )
    [edge] = scip_index_to_call_edges(_idx(doc), resolve_symbol=_raw, run_id="test")
    assert edge.src == caller
    assert edge.dst == callee


def test_occurrence_with_unsupported_range_length_skipped() -> None:
    caller = _sym("foo")
    callee = _sym("bar")
    doc = _doc_with(
        symbols=[scip_pb2.SymbolInformation(symbol=caller), scip_pb2.SymbolInformation(symbol=callee)],
        occurrences=[
            scip_pb2.Occurrence(symbol=caller, symbol_roles=DEFINITION_ROLE, range=[0, 0, 20, 0]),
            # Malformed 2-int range
            scip_pb2.Occurrence(symbol=callee, symbol_roles=0, range=[5, 0]),
        ],
    )
    assert scip_index_to_call_edges(_idx(doc), resolve_symbol=_raw, run_id="test") == []


# ---------------------------------------------------------------------------
# Locals are not endpoints (WI-jikok / INV-kukiz)
# ---------------------------------------------------------------------------


def test_ref_to_a_local_binding_emits_no_edge_even_in_raw_mode() -> None:
    """A ``local <id>`` is document-scoped and never minted as a Symbol
    (see test_scip_index), so an edge naming one — in raw mode as much as
    resolved mode — would name an endpoint nothing carries, and since
    local ids repeat across documents it could resolve to another file's
    binding."""
    outer, local, callee = _sym("outer"), "local 0", _sym("callee")
    doc = _doc_with([
        scip_pb2.Occurrence(symbol=outer, symbol_roles=DEFINITION_ROLE, range=[0, 0, 20, 0]),
        # the local is defined and then read inside ``outer``
        scip_pb2.Occurrence(symbol=local, symbol_roles=DEFINITION_ROLE, range=[2, 8, 9]),
        scip_pb2.Occurrence(symbol=local, symbol_roles=0, range=[3, 8, 9]),
        # control: a global reference in the same body is still emitted
        scip_pb2.Occurrence(symbol=callee, symbol_roles=0, range=[4, 4, 10]),
    ])
    edges = scip_index_to_call_edges(_idx(doc), resolve_symbol=_raw, run_id="test")
    assert [(e.src, e.dst) for e in edges] == [(outer, callee)]


def test_a_local_binding_never_encloses_a_reference() -> None:
    """The src side of the same rule: a local's Definition occurrence must
    not be chosen as the enclosing definition, even when its span happens
    to contain the reference."""
    local, callee = "local 0", _sym("callee")
    doc = _doc_with([
        scip_pb2.Occurrence(symbol=local, symbol_roles=DEFINITION_ROLE, range=[0, 0, 20, 0]),
        scip_pb2.Occurrence(symbol=callee, symbol_roles=0, range=[5, 4, 10]),
    ])
    assert scip_index_to_call_edges(_idx(doc), resolve_symbol=_raw, run_id="test") == []


# ---------------------------------------------------------------------------
# A Definition's extent is its enclosing_range, when the emitter gives one
# ---------------------------------------------------------------------------


def test_enclosing_range_attributes_a_body_reference_to_its_function() -> None:
    """rust-analyzer's Definition ``range`` is the identifier token — one line
    — so with ``range`` alone a reference in a function's BODY is never
    inside the function, and every SCIP edge would be sourced from the
    file's namespace. ``enclosing_range`` is the item range,
    and rust-analyzer populates it on every Definition; ranges below are the
    recorded ones for ``impl#[Counter]increment().`` on the parity sample.
    """
    ns, fn, callee = _sym("ns"), _sym("increment"), _sym("callee")
    doc = _doc_with([
        scip_pb2.Occurrence(
            symbol=ns, symbol_roles=DEFINITION_ROLE,
            range=[0, 0, 32, 0], enclosing_range=[0, 0, 32, 0],
        ),
        scip_pb2.Occurrence(
            symbol=fn, symbol_roles=DEFINITION_ROLE,
            range=[13, 11, 20], enclosing_range=[13, 4, 16, 5],
        ),
        # a reference inside increment's body: line 16 (0-based 15), past the token
        scip_pb2.Occurrence(symbol=callee, symbol_roles=0, range=[15, 8, 14]),
    ])
    edges = scip_index_to_call_edges(_idx(doc), resolve_symbol=_raw, run_id="test")
    assert [(e.src, e.dst) for e in edges] == [(fn, callee)]


def test_without_enclosing_range_a_token_definition_cannot_enclose() -> None:
    """Control for the test above, and the contract for emitters that leave
    ``enclosing_range`` empty: the same document with only ``range`` attributes
    the body reference to the namespace."""
    ns, fn, callee = _sym("ns"), _sym("increment"), _sym("callee")
    doc = _doc_with([
        scip_pb2.Occurrence(symbol=ns, symbol_roles=DEFINITION_ROLE, range=[0, 0, 32, 0]),
        scip_pb2.Occurrence(symbol=fn, symbol_roles=DEFINITION_ROLE, range=[13, 11, 20]),
        scip_pb2.Occurrence(symbol=callee, symbol_roles=0, range=[15, 8, 14]),
    ])
    edges = scip_index_to_call_edges(_idx(doc), resolve_symbol=_raw, run_id="test")
    assert [(e.src, e.dst) for e in edges] == [(ns, callee)]


def test_malformed_enclosing_range_falls_back_to_range() -> None:
    """A length-2 ``enclosing_range`` is treated as absent, not fatal."""
    ns, fn, callee = _sym("ns"), _sym("increment"), _sym("callee")
    doc = _doc_with([
        scip_pb2.Occurrence(symbol=ns, symbol_roles=DEFINITION_ROLE, range=[0, 0, 32, 0]),
        scip_pb2.Occurrence(
            symbol=fn, symbol_roles=DEFINITION_ROLE,
            range=[13, 11, 20], enclosing_range=[13, 4],
        ),
        scip_pb2.Occurrence(symbol=callee, symbol_roles=0, range=[15, 8, 14]),
    ])
    edges = scip_index_to_call_edges(_idx(doc), resolve_symbol=_raw, run_id="test")
    assert [(e.src, e.dst) for e in edges] == [(ns, callee)]


def test_innermost_is_chosen_by_enclosing_range_when_items_nest() -> None:
    """A method inside an impl inside the namespace: the reference in the
    method's body goes to the method, not to the enclosing struct or file."""
    ns, strct, method, callee = _sym("ns"), _sym("Counter"), _sym("increment"), _sym("callee")
    doc = _doc_with([
        scip_pb2.Occurrence(
            symbol=ns, symbol_roles=DEFINITION_ROLE,
            range=[0, 0, 32, 0], enclosing_range=[0, 0, 32, 0],
        ),
        scip_pb2.Occurrence(
            symbol=strct, symbol_roles=DEFINITION_ROLE,
            range=[8, 11, 18], enclosing_range=[8, 0, 20, 1],
        ),
        scip_pb2.Occurrence(
            symbol=method, symbol_roles=DEFINITION_ROLE,
            range=[13, 11, 20], enclosing_range=[13, 4, 16, 5],
        ),
        scip_pb2.Occurrence(symbol=callee, symbol_roles=0, range=[15, 8, 14]),
    ])
    edges = scip_index_to_call_edges(_idx(doc), resolve_symbol=_raw, run_id="test")
    assert [(e.src, e.dst) for e in edges] == [(method, callee)]


# ---------------------------------------------------------------------------
# WI-zapuk / ADR-0057 §7: the edge type comes from the TARGET's declared kind
# ---------------------------------------------------------------------------
#
# Not from ``Occurrence.symbol_roles``: rust-analyzer sets
# ``symbol_roles = 0`` on every reference occurrence in the recorded
# aardvark-dns index, so there is nothing there to map.
# What the producer DOES declare is ``SymbolInformation.kind`` on every
# definition, and a reference whose target is declared callable is a call.

K = scip_pb2.SymbolInformation.Kind


def _one_ref(target_kind: int | None, *, callee_doc_path: str | None = None) -> Edge:
    caller, callee = _sym("foo"), _sym("bar")
    callee_info = (
        scip_pb2.SymbolInformation(symbol=callee)
        if target_kind is None
        else scip_pb2.SymbolInformation(symbol=callee, kind=target_kind)
    )
    caller_doc_symbols = [scip_pb2.SymbolInformation(symbol=caller)]
    caller_doc_occurrences = [
        scip_pb2.Occurrence(symbol=caller, symbol_roles=DEFINITION_ROLE, range=[0, 0, 20, 0]),
        scip_pb2.Occurrence(symbol=callee, symbol_roles=0, range=[5, 4, 10]),
    ]
    if callee_doc_path is None:
        caller_doc_symbols.append(callee_info)
        caller_doc_occurrences.append(
            scip_pb2.Occurrence(symbol=callee, symbol_roles=DEFINITION_ROLE, range=[30, 0, 35, 0]),
        )
        docs = [_doc_with(symbols=caller_doc_symbols, occurrences=caller_doc_occurrences)]
    else:
        docs = [
            _doc_with(symbols=caller_doc_symbols, occurrences=caller_doc_occurrences),
            _doc_with(
                symbols=[callee_info],
                occurrences=[scip_pb2.Occurrence(symbol=callee, symbol_roles=DEFINITION_ROLE, range=[0, 0, 3, 0])],
                path=callee_doc_path,
            ),
        ]
    [edge] = scip_index_to_call_edges(_idx(*docs), resolve_symbol=_raw, run_id="test")
    return edge


class TestEdgeTypeFromTheTargetsDeclaredKind:
    @pytest.mark.parametrize("kind", [
        K.Function, K.Method, K.StaticMethod, K.TraitMethod, K.AbstractMethod, K.Constructor,
    ])
    def test_a_reference_to_a_declared_callable_is_a_call(self, kind: int) -> None:
        edge = _one_ref(kind)
        assert edge.edge_type == "calls"
        # The pathway is unchanged: this is still a span-enclosed occurrence.
        assert edge.evidence_type == "scip_occurrence_ref"

    @pytest.mark.parametrize("kind", [K.Field, K.Variable, K.Constant, K.Struct, K.Enum, K.TypeAlias, K.Module])
    def test_a_reference_to_a_declared_non_callable_stays_a_reference(self, kind: int) -> None:
        assert _one_ref(kind).edge_type == "references"

    def test_an_undeclared_target_kind_reads_the_descriptor(self) -> None:
        """An emitter that leaves ``kind`` unset (scip-python 0.6.6 on every
        symbol, WI-nanom) is answered by the SCIP descriptor grammar: the
        ``_sym`` helper's METHOD descriptor is callable, so ``calls``. The
        TERM-descriptor counterpart stays ``references`` (see the WI-nanom
        block below)."""
        assert _one_ref(None).edge_type == "calls"

    def test_the_callee_declared_in_another_document_is_still_a_call(self) -> None:
        """The kind lives with the DEFINING document's SymbolInformation; a
        cross-file call must read it from there, not from the caller's."""
        assert _one_ref(K.Function, callee_doc_path="other.py").edge_type == "calls"

    def test_role_bits_are_still_preserved_but_do_not_decide(self) -> None:
        """rust-analyzer sets no role bits; an emitter that does keeps them
        in meta for a later reader. No read/write edge type is minted from
        them here — no recorded producer sets them yet (ADR-0057 §12)."""
        caller, callee = _sym("foo"), _sym("bar")
        doc = _doc_with(
            symbols=[scip_pb2.SymbolInformation(symbol=caller),
                     scip_pb2.SymbolInformation(symbol=callee, kind=K.Variable)],
            occurrences=[
                scip_pb2.Occurrence(symbol=caller, symbol_roles=DEFINITION_ROLE, range=[0, 0, 20, 0]),
                scip_pb2.Occurrence(symbol=callee, symbol_roles=scip_pb2.SymbolRole.WriteAccess, range=[5, 4, 10]),
                scip_pb2.Occurrence(symbol=callee, symbol_roles=DEFINITION_ROLE, range=[30, 0, 35, 0]),
            ],
        )
        [edge] = scip_index_to_call_edges(_idx(doc), resolve_symbol=_raw, run_id="test")
        assert edge.edge_type == "references"
        assert edge.meta["symbol_roles"] == int(scip_pb2.SymbolRole.WriteAccess)


# ---------------------------------------------------------------------------
# WI-nanom: a producer that declares NO SymbolInformation.kind at all
# (scip-python 0.6.6 leaves kind == 0 on every symbol) would otherwise get
# only `references` — every call site typed as a bare reference. When the
# producer is silent
# the SCIP descriptor grammar still says what is callable: a METHOD
# descriptor (`name().`) is a function or method. A declared kind, when
# present, keeps winning (WI-gapup).
# ---------------------------------------------------------------------------


def _term(name: str) -> str:
    return f"scip-python pypi pkg 0.1.0 mod/{name}."


def _call_site(callee: str, *, declared_kind: int = 0) -> scip_pb2.Index:
    caller = _sym("caller")
    return _idx(_doc_with(
        symbols=[
            scip_pb2.SymbolInformation(symbol=caller),
            scip_pb2.SymbolInformation(symbol=callee, kind=declared_kind),
        ],
        occurrences=[
            scip_pb2.Occurrence(symbol=caller, symbol_roles=DEFINITION_ROLE, range=[0, 0, 20, 0]),
            scip_pb2.Occurrence(symbol=callee, symbol_roles=0, range=[5, 4, 10]),
            scip_pb2.Occurrence(symbol=callee, symbol_roles=DEFINITION_ROLE, range=[30, 0, 35, 0]),
        ],
    ))


def test_an_undeclared_kind_falls_back_to_the_method_descriptor_for_calls() -> None:
    [edge] = scip_index_to_call_edges(_call_site(_sym("callee")), resolve_symbol=_raw, run_id="test")
    assert edge.edge_type == "calls"


def test_an_undeclared_kind_with_a_term_descriptor_is_a_reference() -> None:
    [edge] = scip_index_to_call_edges(_call_site(_term("value")), resolve_symbol=_raw, run_id="test")
    assert edge.edge_type == "references"


def test_a_declared_non_callable_kind_beats_the_method_descriptor() -> None:
    from hypergumbo_core.scip.index import symbol_information_kind_values

    variable = symbol_information_kind_values()["Variable"]
    [edge] = scip_index_to_call_edges(_call_site(_sym("callee"), declared_kind=variable), resolve_symbol=_raw, run_id="test")
    assert edge.edge_type == "references"


def test_a_kind_declared_among_the_outside_symbols_decides_too() -> None:
    """A symbol the index does not define has its record in
    ``external_symbols``. A callable kind there makes a reference to a
    term-suffixed target a call (a Go interface's method, which scip-go
    writes like a field); a document's own record wins where both speak."""
    from hypergumbo_core.scip.index import symbol_information_kind_values

    kinds = symbol_information_kind_values()
    outside = _call_site(_term("Write"))
    outside.external_symbols.add(symbol=_term("Write"), kind=kinds["AbstractMethod"])
    [edge] = scip_index_to_call_edges(outside, resolve_symbol=_raw, run_id="test")
    assert edge.edge_type == "calls"

    both = _call_site(_term("Write"), declared_kind=kinds["Field"])
    both.external_symbols.add(symbol=_term("Write"), kind=kinds["AbstractMethod"])
    [edge] = scip_index_to_call_edges(both, resolve_symbol=_raw, run_id="test")
    assert edge.edge_type == "references"

    silent = _call_site(_term("Write"))
    silent.external_symbols.add(symbol=_term("Write"))  # a record with no kind says nothing
    [edge] = scip_index_to_call_edges(silent, resolve_symbol=_raw, run_id="test")
    assert edge.edge_type == "references"


def test_the_resolver_is_required() -> None:
    """No raw pass-through: omitting the resolver is a TypeError, not
    edges whose src is a SCIP symbol string that names no node."""
    with pytest.raises(TypeError):
        scip_index_to_call_edges(scip_pb2.Index(), run_id="test")  # type: ignore[call-arg]


# ---------------------------------------------------------------------------
# ``meta["callee_token"]``: stamped only when the producer's translation
# passes ``site_position``, the function that says what a column is in bytes.
# ---------------------------------------------------------------------------


def test_site_position_stamps_the_token_on_a_call() -> None:
    asked: list[tuple[str, int, int]] = []

    def position(document: str, line: int, column: int) -> tuple[int, int]:
        asked.append((document, line, column))
        return line + 1, column + 100

    [edge] = scip_index_to_call_edges(
        _call_site(_sym("callee")), resolve_symbol=_raw, run_id="test", site_position=position)
    assert edge.edge_type == "calls"
    assert asked == [("mod.py", 5, 4)]
    assert edge.meta["callee_token"] == [6, 104]


def test_site_position_leaves_a_reference_unstamped() -> None:
    [edge] = scip_index_to_call_edges(
        _call_site(_term("value")), resolve_symbol=_raw, run_id="test",
        site_position=lambda document, line, column: (line + 1, column))
    assert edge.edge_type == "references"
    assert "callee_token" not in edge.meta


def test_without_site_position_no_token_is_stamped() -> None:
    """The control: the Rust and Python arms pass none, and their edges
    keep exactly the meta they had."""
    [edge] = scip_index_to_call_edges(_call_site(_sym("callee")), resolve_symbol=_raw, run_id="test")
    assert set(edge.meta) == {"scip_src_symbol", "scip_dst_symbol", "symbol_roles"}


# ---------------------------------------------------------------------------
# ``namespaces_enclose=False``: a namespace Definition (``name/``) is no
# caller. scip-typescript gives each file's namespace an extent over the file.
# ---------------------------------------------------------------------------


def _top_level_call() -> scip_pb2.Index:
    namespace = "scip-typescript npm p 1.0.0 src/`a.ts`/"
    function = "scip-typescript npm p 1.0.0 src/`a.ts`/f()."
    return _idx(_doc_with(path="src/a.ts", occurrences=[
        scip_pb2.Occurrence(symbol=namespace, symbol_roles=DEFINITION_ROLE,
                            range=[0, 0, 0], enclosing_range=[0, 0, 40, 0]),
        scip_pb2.Occurrence(symbol=function, symbol_roles=DEFINITION_ROLE,
                            range=[1, 9, 10], enclosing_range=[1, 0, 3, 1]),
        scip_pb2.Occurrence(symbol=function, symbol_roles=0, range=[10, 0, 1]),
    ]))


def test_by_default_a_namespace_encloses_top_level_code() -> None:
    """The control: the Rust and Python arms keep what they had."""
    [edge] = scip_index_to_call_edges(_top_level_call(), resolve_symbol=_raw, run_id="test")
    assert edge.src.endswith("src/`a.ts`/")


def test_a_namespace_that_may_not_enclose_sources_no_edge() -> None:
    assert scip_index_to_call_edges(
        _top_level_call(), resolve_symbol=_raw, run_id="test", namespaces_enclose=False) == []


def test_inside_a_function_the_call_is_still_the_functions() -> None:
    index = _top_level_call()
    index.documents[0].occurrences[2].range[:] = [2, 4, 5]
    target = "scip-typescript npm p 1.0.0 src/`a.ts`/g()."
    index.documents[0].occurrences[2].symbol = target
    [edge] = scip_index_to_call_edges(
        index, resolve_symbol=_raw, run_id="test", namespaces_enclose=False)
    assert (edge.src, edge.dst) == ("scip-typescript npm p 1.0.0 src/`a.ts`/f().", target)


def test_a_malformed_symbol_is_no_namespace() -> None:
    from hypergumbo_core.scip.calls import _is_namespace

    assert _is_namespace("scip-typescript npm p 1.0.0 src/`a.ts`/") is True
    assert _is_namespace("scip-typescript npm p 1.0.0 src/`a.ts`/f().") is False
    assert _is_namespace("not a symbol") is False


def test_a_declared_namespace_block_is_no_caller_either() -> None:
    """A TypeScript ``namespace Inner { ... }`` block is a NAMESPACE descriptor
    nested in the file's: a top-level call inside it sources no edge, while the
    same index with namespaces allowed to enclose credits the inner block."""
    index = _top_level_call()
    inner = "scip-typescript npm p 1.0.0 src/`a.ts`/Inner/"
    index.documents[0].occurrences.insert(1, scip_pb2.Occurrence(
        symbol=inner, symbol_roles=DEFINITION_ROLE,
        range=[8, 10, 15], enclosing_range=[8, 0, 12, 1]))
    [edge] = scip_index_to_call_edges(index, resolve_symbol=_raw, run_id="test")
    assert edge.src == inner
    assert scip_index_to_call_edges(
        index, resolve_symbol=_raw, run_id="test", namespaces_enclose=False) == []


# ---------------------------------------------------------------------------
# ``types_enclose_members=False``: a reference in a type's body that no
# member's extent contains sits in a member the index gives no extent for (a
# field's type, an accessor's body). It is credited to none, not to the type.
# scip-typescript gives a field's Definition no ``enclosing_range``.
# ---------------------------------------------------------------------------

_TS = "scip-typescript npm p 1.0.0 src/`a.ts`/"


def _class_with_a_typed_field() -> scip_pb2.Index:
    """``class C<T> implements I {`` (line 0) / ``inner: I | null;`` (1) /
    ``run() {`` (3) / ``const x: I = this;`` (4) / ``}`` / ``}`` (6)."""
    cls, iface = _TS + "C#", _TS + "I#"
    return _idx(_doc_with(path="src/a.ts", occurrences=[
        scip_pb2.Occurrence(symbol=iface, symbol_roles=DEFINITION_ROLE,
                            range=[10, 17, 18], enclosing_range=[10, 0, 12, 1]),
        scip_pb2.Occurrence(symbol=cls, symbol_roles=DEFINITION_ROLE,
                            range=[0, 6, 7], enclosing_range=[0, 0, 6, 1]),
        # A type parameter is part of the header, not a member.
        scip_pb2.Occurrence(symbol=cls + "[T]", symbol_roles=DEFINITION_ROLE, range=[0, 8, 9]),
        scip_pb2.Occurrence(symbol=iface, symbol_roles=0, range=[0, 22, 23]),
        # The field: a Definition with no extent, and its type after its name.
        scip_pb2.Occurrence(symbol=cls + "inner.", symbol_roles=DEFINITION_ROLE, range=[1, 2, 7]),
        scip_pb2.Occurrence(symbol=iface, symbol_roles=0, range=[1, 9, 10]),
        scip_pb2.Occurrence(symbol=cls + "run().", symbol_roles=DEFINITION_ROLE,
                            range=[3, 2, 5], enclosing_range=[3, 2, 5, 3]),
        scip_pb2.Occurrence(symbol=iface, symbol_roles=0, range=[4, 13, 14]),
    ]))


def _shapes(edges: "list[Edge]") -> "set[tuple[str, str, int]]":
    return {(e.src.removeprefix(_TS), e.dst.removeprefix(_TS), e.line) for e in edges}


def test_reach_the_field_has_no_extent_and_its_type_is_inside_the_class() -> None:
    occurrences = _class_with_a_typed_field().documents[0].occurrences
    [field] = [o for o in occurrences if o.symbol == _TS + "C#inner."]
    assert field.symbol_roles & DEFINITION_ROLE and not len(field.enclosing_range)
    assert [list(o.range) for o in occurrences
            if o.symbol == _TS + "I#" and not o.symbol_roles] == [[0, 22, 23], [1, 9, 10], [4, 13, 14]]


def test_by_default_the_class_is_credited_with_its_fields_type() -> None:
    """The control: the Rust and Python arms keep what they had."""
    assert _shapes(scip_index_to_call_edges(
        _class_with_a_typed_field(), resolve_symbol=_raw, run_id="test")) == {
        ("C#", "I#", 1), ("C#", "I#", 2), ("C#run().", "I#", 5)}


def test_a_fields_type_is_no_reference_of_its_class() -> None:
    assert _shapes(scip_index_to_call_edges(
        _class_with_a_typed_field(), resolve_symbol=_raw, run_id="test",
        types_enclose_members=False)) == {("C#", "I#", 1), ("C#run().", "I#", 5)}


def test_a_method_body_keeps_its_reference_and_the_header_its_own() -> None:
    """The controls: a reference inside a member's extent is the member's,
    and a header token (after a type parameter, before the first member) is
    the type's, for the heritage absorption to read."""
    edges = _shapes(scip_index_to_call_edges(
        _class_with_a_typed_field(), resolve_symbol=_raw, run_id="test",
        types_enclose_members=False))
    assert ("C#run().", "I#", 5) in edges and ("C#", "I#", 1) in edges


def test_a_type_with_no_member_keeps_every_reference_in_it() -> None:
    """``type U = I | J``: no member, so no body; its references are its own."""
    alias, iface = _TS + "U#", _TS + "I#"
    index = _idx(_doc_with(path="src/a.ts", occurrences=[
        scip_pb2.Occurrence(symbol=alias, symbol_roles=DEFINITION_ROLE,
                            range=[0, 5, 6], enclosing_range=[0, 0, 20]),
        scip_pb2.Occurrence(symbol=iface, symbol_roles=0, range=[0, 9, 10]),
    ]))
    assert _shapes(scip_index_to_call_edges(
        index, resolve_symbol=_raw, run_id="test", types_enclose_members=False)) == {
        ("U#", "I#", 1)}


def test_a_type_defined_twice_in_a_document_has_a_body_of_each() -> None:
    """Two Definitions of one type symbol (scip-python names a class nested in
    two methods alike): each body starts at the member inside ITS extent."""
    from hypergumbo_core.scip.calls import type_body_starts

    cls = _TS + "Outer#Local#"
    defs = [
        (cls, (0, 6), (0, 0, 3, 1)), (cls + "x.", (1, 2), (1, 2, 1, 3)),
        (cls, (10, 6), (10, 0, 13, 1)), (cls + "y.", (11, 2), (11, 2, 11, 3)),
    ]
    assert type_body_starts(defs) == {0: (1, 2), 2: (11, 2)}
