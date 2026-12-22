# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the SCIP Index → hypergumbo Edge translation (WI-mafut Phase 2 Slice C).

These tests drive :func:`hypergumbo_core.scip.edges.scip_index_to_edges`,
the pure-function translator that emits hypergumbo ``Edge`` objects from
a parsed SCIP ``Index``. Slice C covers the explicit
``SymbolInformation.relationships`` signal only — occurrence refs
(non-Definition ``Occurrence``-level call sites) require an
enclosing-symbol resolver that is not part of the SCIP wire format and
lives in a later slice / separate linker.

Behavioural contract pinned here:

* Each ``Relationship`` on a ``SymbolInformation`` fans out to one edge
  per DISTINCT edge type its set flags map to — ``is_implementation`` →
  ``implements``; ``is_reference``, ``is_type_definition`` and
  ``is_definition`` → ``references``, the flag kept on
  ``meta["scip_relationship_flag"]`` (INV-dahuh: the last two used to mint
  the unregistered ``has_type`` / ``defined_by``).
* ``src`` is the ``SymbolInformation.symbol`` that carries the
  relationship; ``dst`` is ``Relationship.symbol``. This direction is
  intuitive: "X implements Y" reads as edge ``X --implements--> Y``.
* Every endpoint goes through the REQUIRED ``resolve_symbol`` callable
  (there is no raw pass-through: an edge whose src is a SCIP symbol
  string names no node, WI-tatop). Most tests here pass :func:`_raw`, an
  identity resolver, so they read the translation itself in SCIP strings.
* Per WI-zakub §1 (rust-analyzer leaves ``relationships`` empty), a SCIP
  Index with zero populated ``Relationship`` entries produces an empty
  list silently. The translator does not log — callers that want the
  WI-zakub hint log at their own boundary.
* ``Relationship.symbol`` that matches the enclosing
  ``SymbolInformation.symbol`` produces no self-edge; self-reference is
  uninformative and downstream slice/rank code prefers the absence.
"""
from __future__ import annotations

import pytest

from hypergumbo_core.edge_types import all_edge_type_names
from hypergumbo_core.ir import Edge, mint_edge_id
from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_core.scip.calls import scip_index_to_call_edges
from hypergumbo_core.scip.edges import (
    _RELATION_EDGE_TYPES,
    absorb_heritage_references,
    scip_index_to_edges,
)


def _raw(symbol: str, _document: str) -> str:
    """Identity resolver: the endpoint is the SCIP symbol string itself."""
    return symbol


def _sym(name: str) -> str:
    return f"scip-python pypi pkg 0.1.0 mod/{name}()."


def _type(name: str) -> str:
    """A TYPE descriptor (``Name#``): an implementation between two types is
    ``implements`` when the target is declared an interface, else
    ``extends``; between two methods it is ``overrides``."""
    return f"scip-python pypi pkg 0.1.0 mod/{name}#"


INTERFACE = scip_pb2.SymbolInformation.Kind.Value("Interface")
CLASS = scip_pb2.SymbolInformation.Kind.Value("Class")


def _definition(symbol: str, line: int = 0) -> scip_pb2.Occurrence:
    """The Definition a record is placed at: an edge is on its line."""
    return scip_pb2.Occurrence(symbol=symbol, range=[line, 0, 1], symbol_roles=1)


def _idx_with_relationship(
    *, src_symbol: str, rel_symbol: str, rel_kind: int = 0, **flags,
) -> scip_pb2.Index:
    """One relationship; ``rel_kind`` declares the target's kind on an
    external symbol (0: undeclared, as scip-python leaves every kind)."""
    doc = scip_pb2.Document(
        language="python",
        relative_path="mod.py",
        occurrences=[_definition(src_symbol)],
        symbols=[
            scip_pb2.SymbolInformation(
                symbol=src_symbol,
                relationships=[scip_pb2.Relationship(symbol=rel_symbol, **flags)],
            )
        ],
    )
    external = [scip_pb2.SymbolInformation(symbol=rel_symbol, kind=rel_kind)] if rel_kind else []
    return scip_pb2.Index(documents=[doc], external_symbols=external)


# ---------------------------------------------------------------------------
# Happy paths — one flag each
# ---------------------------------------------------------------------------


def test_empty_index_emits_no_edges() -> None:
    assert scip_index_to_edges(scip_pb2.Index(), resolve_symbol=_raw, run_id="test") == []


def test_symbol_without_relationships_emits_no_edges() -> None:
    idx = scip_pb2.Index(documents=[
        scip_pb2.Document(
            language="python", relative_path="mod.py",
            symbols=[scip_pb2.SymbolInformation(symbol=_sym("foo"))],
        )
    ])
    assert scip_index_to_edges(idx, resolve_symbol=_raw, run_id="test") == []


def test_is_implementation_produces_implements_edge() -> None:
    src = _type("Impl")
    dst = _type("Trait")
    idx = _idx_with_relationship(
        src_symbol=src, rel_symbol=dst, rel_kind=INTERFACE, is_implementation=True)
    [e] = scip_index_to_edges(idx, resolve_symbol=_raw, run_id="test")
    assert isinstance(e, Edge)
    assert e.src == src
    assert e.dst == dst
    assert e.edge_type == "implements"
    assert e.origin == ["scip"]


def test_is_type_definition_produces_references_edge() -> None:
    src = _sym("x")
    dst = _sym("int")
    idx = _idx_with_relationship(src_symbol=src, rel_symbol=dst, is_type_definition=True)
    [e] = scip_index_to_edges(idx, resolve_symbol=_raw, run_id="test")
    assert e.edge_type == "references"
    assert e.meta is not None
    assert e.meta["scip_relationship_flag"] == "is_type_definition"


def test_is_reference_produces_references_edge() -> None:
    src = _sym("a")
    dst = _sym("b")
    idx = _idx_with_relationship(src_symbol=src, rel_symbol=dst, is_reference=True)
    [e] = scip_index_to_edges(idx, resolve_symbol=_raw, run_id="test")
    assert e.edge_type == "references"


def test_is_definition_produces_references_edge() -> None:
    src = _sym("alias")
    dst = _sym("canonical")
    idx = _idx_with_relationship(src_symbol=src, rel_symbol=dst, is_definition=True)
    [e] = scip_index_to_edges(idx, resolve_symbol=_raw, run_id="test")
    assert e.edge_type == "references"
    assert e.meta is not None
    assert e.meta["scip_relationship_flag"] == "is_definition"


# ---------------------------------------------------------------------------
# Multiple flags, multiple relationships, multiple documents
# ---------------------------------------------------------------------------


def test_multiple_flags_on_one_relationship_fan_out() -> None:
    src = _type("Foo")
    dst = _type("Bar")
    idx = _idx_with_relationship(
        src_symbol=src, rel_symbol=dst, rel_kind=INTERFACE,
        is_implementation=True,
        is_type_definition=True,
    )
    result = scip_index_to_edges(idx, resolve_symbol=_raw, run_id="test")
    edge_types = sorted(e.edge_type for e in result)
    assert edge_types == ["implements", "references"]


def test_an_implementation_flagged_for_find_references_is_not_also_a_reference() -> None:
    """scip-typescript sets ``is_reference`` beside ``is_implementation`` on
    one Relationship (``MyService#run(). -> IService#run().``). In scip.proto
    ``is_reference`` means "include in Find references", not that the source
    refers to the target in code: the one relationship is one edge."""
    idx = _idx_with_relationship(
        src_symbol=_type("Impl"), rel_symbol=_type("Iface"), rel_kind=INTERFACE,
        is_implementation=True, is_reference=True,
    )
    edges = scip_index_to_edges(idx, resolve_symbol=_raw, run_id="test")
    assert [e.edge_type for e in edges] == ["implements"]


def test_a_reference_flag_without_implementation_is_still_a_reference() -> None:
    """Control: only the implementation's ``is_reference`` is dropped."""
    idx = _idx_with_relationship(
        src_symbol=_type("Impl"), rel_symbol=_type("Iface"), is_reference=True,
    )
    [e] = scip_index_to_edges(idx, resolve_symbol=_raw, run_id="test")
    assert e.edge_type == "references"
    assert e.meta is not None and e.meta["scip_relationship_flag"] == "is_reference"


def test_a_method_implementing_a_method_overrides_it() -> None:
    """Both endpoints METHOD descriptors (``().``): the relationship is the
    method-level ``overrides``, not the type-level ``implements`` (which sits
    in the class is-a set)."""
    sub = "scip-typescript npm pkg 1.0.0 src/`main.ts`/MyService#run()."
    base = "scip-typescript npm pkg 1.0.0 src/`main.ts`/IService#run()."
    idx = _idx_with_relationship(
        src_symbol=sub, rel_symbol=base, is_implementation=True, is_reference=True,
    )
    [e] = scip_index_to_edges(idx, resolve_symbol=_raw, run_id="test")
    assert (e.src, e.dst, e.edge_type) == (sub, base, "overrides")
    assert e.meta is not None and e.meta["scip_relationship_flag"] == "is_implementation"


class TestATypeImplementationIsExtendsUnlessTheTargetIsAnInterface:
    """SCIP has one flag for ``extends`` and ``implements``: scip-typescript
    sets ``is_implementation`` on ``class A extends B``, scip-python on every
    base class. The declared kind decides."""

    def _type_of(self, *, src_kind: int = 0, dst_kind: int = 0) -> str:
        src, dst = _type("A"), _type("B")
        doc = scip_pb2.Document(
            language="typescript", relative_path="mod.ts", occurrences=[_definition(src)],
            symbols=[
            scip_pb2.SymbolInformation(symbol=src, kind=src_kind, relationships=[
                scip_pb2.Relationship(symbol=dst, is_implementation=True)]),
            scip_pb2.SymbolInformation(symbol=dst, kind=dst_kind),
            ])
        [edge] = scip_index_to_edges(
            scip_pb2.Index(documents=[doc]), resolve_symbol=_raw, run_id="t")
        return edge.edge_type

    def test_a_class_and_an_interface(self) -> None:
        assert self._type_of(src_kind=CLASS, dst_kind=INTERFACE) == "implements"
        assert self._type_of(dst_kind=INTERFACE) == "implements"

    def test_two_classes_two_interfaces_and_undeclared_kinds(self) -> None:
        assert self._type_of(src_kind=CLASS, dst_kind=CLASS) == "extends"
        assert self._type_of(src_kind=INTERFACE, dst_kind=INTERFACE) == "extends"
        assert self._type_of() == "extends"  # scip-python: every base class

    def test_an_external_targets_declared_kind_counts(self) -> None:
        idx = _idx_with_relationship(
            src_symbol=_type("A"), rel_symbol=_type("B"), rel_kind=INTERFACE,
            is_implementation=True)
        [edge] = scip_index_to_edges(idx, resolve_symbol=_raw, run_id="t")
        assert edge.edge_type == "implements"


def test_an_implementation_with_one_method_endpoint_stays_implements() -> None:
    """Control: a type on either end keeps ``implements``."""
    method = "scip-typescript npm pkg 1.0.0 src/`main.ts`/MyService#run()."
    iface = "scip-typescript npm pkg 1.0.0 src/`main.ts`/IService#"
    for src, dst in ((method, iface), (iface, method), (method, "malformed"), ("malformed", iface)):
        idx = _idx_with_relationship(src_symbol=src, rel_symbol=dst, is_implementation=True)
        [e] = scip_index_to_edges(idx, resolve_symbol=_raw, run_id="test")
        assert e.edge_type == "implements"


def test_flags_sharing_an_edge_type_emit_it_once() -> None:
    """``is_reference`` + ``is_type_definition`` + ``is_definition`` all map
    to ``references``; three edges would share one id (src, dst, type,
    line), so the first flag in map order names the one edge."""
    idx = _idx_with_relationship(
        src_symbol=_sym("Foo"), rel_symbol=_sym("Bar"),
        is_type_definition=True, is_reference=True, is_definition=True,
    )
    [e] = scip_index_to_edges(idx, resolve_symbol=_raw, run_id="test")
    assert e.edge_type == "references"
    assert e.meta is not None
    assert e.meta["scip_relationship_flag"] == "is_reference"


def test_multiple_relationships_each_emit_edges() -> None:
    src = _sym("Multi")
    doc = scip_pb2.Document(
        language="python", relative_path="mod.py", occurrences=[_definition(src)],
        symbols=[scip_pb2.SymbolInformation(
            symbol=src,
            relationships=[
                scip_pb2.Relationship(symbol=_sym("A"), is_implementation=True),
                scip_pb2.Relationship(symbol=_sym("B"), is_reference=True),
            ],
        )],
    )
    idx = scip_pb2.Index(documents=[doc])
    result = scip_index_to_edges(idx, resolve_symbol=_raw, run_id="test")
    assert len(result) == 2
    dsts = {e.dst for e in result}
    assert dsts == {_sym("A"), _sym("B")}


def test_relationship_with_no_flags_produces_no_edges() -> None:
    # Protobuf allows all-false relationships — skip them.
    src = _sym("x")
    idx = _idx_with_relationship(src_symbol=src, rel_symbol=_sym("y"))
    assert scip_index_to_edges(idx, resolve_symbol=_raw, run_id="test") == []


def test_self_reference_relationship_is_dropped() -> None:
    sym = _sym("self")
    idx = _idx_with_relationship(src_symbol=sym, rel_symbol=sym, is_reference=True)
    assert scip_index_to_edges(idx, resolve_symbol=_raw, run_id="test") == []


def test_multiple_documents_each_contribute() -> None:
    d1 = scip_pb2.Document(
        language="python", relative_path="a.py", occurrences=[_definition(_type("A"))],
        symbols=[scip_pb2.SymbolInformation(
            symbol=_type("A"),
            relationships=[scip_pb2.Relationship(symbol=_type("B"), is_implementation=True)],
        )],
    )
    d2 = scip_pb2.Document(
        language="python", relative_path="b.py", occurrences=[_definition(_sym("C"))],
        symbols=[scip_pb2.SymbolInformation(
            symbol=_sym("C"),
            relationships=[scip_pb2.Relationship(symbol=_sym("D"), is_type_definition=True)],
        )],
    )
    idx = scip_pb2.Index(documents=[d1, d2])
    result = scip_index_to_edges(idx, resolve_symbol=_raw, run_id="test")
    assert len(result) == 2
    types = {e.edge_type for e in result}
    assert types == {"extends", "references"}  # no kind declared: a base class


# ---------------------------------------------------------------------------
# resolve_symbol hook
# ---------------------------------------------------------------------------


def test_resolve_symbol_rewrites_both_endpoints() -> None:
    src = _sym("s")
    dst = _sym("d")
    idx = _idx_with_relationship(src_symbol=src, rel_symbol=dst, is_implementation=True)

    mapping = {src: "python:s.py:1-1:s:class", dst: "python:d.py:1-1:d:class"}

    seen: list[str] = []

    def resolve(scip_symbol: str, document: str) -> "str | None":
        seen.append(document)
        return mapping.get(scip_symbol)

    [e] = scip_index_to_edges(idx, resolve_symbol=resolve, run_id="test")
    assert e.src == mapping[src]
    assert e.dst == mapping[dst]
    # INV-sipod: both ends are read in the SymbolInformation's Document.
    assert seen == [idx.documents[0].relative_path] * 2


def test_resolve_symbol_returning_none_for_src_skips_edge() -> None:
    src = _sym("s")
    dst = _sym("d")
    idx = _idx_with_relationship(src_symbol=src, rel_symbol=dst, is_implementation=True)

    # When src cannot be resolved, no edge is emitted at all.
    result = scip_index_to_edges(
        idx,
        resolve_symbol=lambda s, _doc: None if s == src else "python:resolved:1-1:x:class",

        run_id="test",
    )
    assert result == []


def test_resolve_symbol_returning_none_for_dst_skips_edge() -> None:
    src = _sym("s")
    dst = _sym("d")
    idx = _idx_with_relationship(src_symbol=src, rel_symbol=dst, is_implementation=True)

    result = scip_index_to_edges(
        idx,
        resolve_symbol=lambda s, _doc: None if s == dst else "python:resolved:1-1:x:class",

        run_id="test",
    )
    assert result == []


# ---------------------------------------------------------------------------
# Evidence / provenance fields
# ---------------------------------------------------------------------------


def test_edge_carries_scip_evidence_type_and_origin() -> None:
    src = _sym("s")
    dst = _sym("d")
    idx = _idx_with_relationship(src_symbol=src, rel_symbol=dst, is_implementation=True)
    [e] = scip_index_to_edges(idx, resolve_symbol=_raw, run_id="test")
    assert e.origin == ["scip"]
    assert e.evidence_type.startswith("scip_")
    assert e.confidence > 0.0


def test_edge_meta_includes_scip_endpoints() -> None:
    src = _sym("s")
    dst = _sym("d")
    idx = _idx_with_relationship(src_symbol=src, rel_symbol=dst, is_implementation=True)
    [e] = scip_index_to_edges(idx, resolve_symbol=_raw, run_id="test")
    assert e.meta is not None
    assert e.meta.get("scip_src_symbol") == src
    assert e.meta.get("scip_dst_symbol") == dst


# ---------------------------------------------------------------------------
# Locals are not endpoints (WI-jikok / INV-kukiz)
# ---------------------------------------------------------------------------


def test_relationship_touching_a_local_binding_emits_no_edge() -> None:
    """Same rule as the Symbol and Occurrence shims: a ``local <id>`` is
    document-scoped and never minted, so no Relationship edge may name one
    at either end. rust-analyzer leaves ``relationships`` empty, so this is
    a contract for the other SCIP emitters."""
    to_local = _idx_with_relationship(
        src_symbol=_sym("f"), rel_symbol="local 3", is_reference=True,
    )
    assert scip_index_to_edges(to_local, resolve_symbol=_raw, run_id="test") == []
    from_local = _idx_with_relationship(
        src_symbol="local 3", rel_symbol=_sym("f"), is_reference=True,
    )
    assert scip_index_to_edges(from_local, resolve_symbol=_raw, run_id="test") == []


# ---------------------------------------------------------------------------
# An edge is on the line its relationship is written: the source's Definition
# ---------------------------------------------------------------------------


def _method(name: str) -> str:
    return f"scip-typescript npm pkg 1.0.0 src/`main.ts`/{name}()."


def test_a_relationship_edge_is_on_the_line_of_its_sources_definition() -> None:
    """``run()`` of ``MyService`` (named on 0-indexed line 25) implementing
    ``IService.run``: the ``overrides`` edge is on line 26, the line the
    method is declared on, never 0 (docs/schema.json: an edge's ``line`` is at
    least 1), and its id is minted from that line."""
    src, dst = _method("MyService#run"), _method("IService#run")
    doc = scip_pb2.Document(
        language="typescript", relative_path="src/main.ts",
        occurrences=[scip_pb2.Occurrence(
            symbol=src, range=[25, 2, 5], enclosing_range=[25, 2, 27, 3], symbol_roles=1)],
        symbols=[scip_pb2.SymbolInformation(symbol=src, relationships=[
            scip_pb2.Relationship(symbol=dst, is_implementation=True, is_reference=True)])],
    )
    [edge] = scip_index_to_edges(
        scip_pb2.Index(documents=[doc]), resolve_symbol=_raw, run_id="test")
    assert (edge.edge_type, edge.line) == ("overrides", 26)
    assert edge.id == mint_edge_id(src, dst, "overrides", 26)


def test_each_record_of_a_moniker_defined_twice_is_on_its_own_definitions_line() -> None:
    """Two records under one moniker (WI-pukar): each record's edge starts at
    the node placed at its own Definition, and is on that Definition's line."""
    src, first, second = _type("Twice"), _type("A"), _type("B")
    doc = scip_pb2.Document(
        language="python", relative_path="mod.py",
        occurrences=[
            scip_pb2.Occurrence(symbol=src, range=[2, 6, 11], symbol_roles=1),
            scip_pb2.Occurrence(symbol=src, range=[9, 6, 11], symbol_roles=1),
        ],
        symbols=[
            scip_pb2.SymbolInformation(symbol=src, relationships=[
                scip_pb2.Relationship(symbol=first, is_implementation=True)]),
            scip_pb2.SymbolInformation(symbol=src, relationships=[
                scip_pb2.Relationship(symbol=second, is_implementation=True)]),
        ],
    )
    def resolve(symbol: str, _document: str, *, defined_at: "tuple[int, int] | None" = None) -> str:
        return symbol if defined_at is None else f"{symbol}@{defined_at[0]}"

    edges = scip_index_to_edges(
        scip_pb2.Index(documents=[doc]), resolve_symbol=resolve, run_id="test")
    assert {(e.src, e.dst, e.line) for e in edges} == {
        (f"{src}@3", first, 3), (f"{src}@10", second, 10)}


def test_a_record_with_no_definition_of_its_own_writes_no_relationship_edge() -> None:
    """A record the Document gives no Definition is placed nowhere: no node is
    minted from it (:mod:`.index`), and its relationship has no line to be on.
    It is written as no edge, not as an edge on line 0."""
    src, dst = _method("Other#run"), _method("IService#run")
    doc = scip_pb2.Document(
        language="typescript", relative_path="src/main.ts",
        symbols=[scip_pb2.SymbolInformation(symbol=src, relationships=[
            scip_pb2.Relationship(symbol=dst, is_implementation=True)])],
    )
    assert scip_index_to_edges(
        scip_pb2.Index(documents=[doc]), resolve_symbol=_raw, run_id="test") == []


def test_a_definition_with_a_malformed_range_places_no_edge() -> None:
    """A Definition whose ``range`` is neither 3 nor 4 integers names no line."""
    src, dst = _method("Bad#run"), _method("IService#run")
    doc = scip_pb2.Document(
        language="typescript", relative_path="src/main.ts",
        occurrences=[scip_pb2.Occurrence(symbol=src, range=[4, 2], symbol_roles=1)],
        symbols=[scip_pb2.SymbolInformation(symbol=src, relationships=[
            scip_pb2.Relationship(symbol=dst, is_implementation=True)])],
    )
    assert scip_index_to_edges(
        scip_pb2.Index(documents=[doc]), resolve_symbol=_raw, run_id="test") == []


# ---------------------------------------------------------------------------
# INV-dahuh: the relationship map stays on the edge-type axis
# ---------------------------------------------------------------------------


class TestRelationMapConformance:
    """``_RELATION_EDGE_TYPES`` is a list of tuples, which no edge-type gate
    could read until the producer gates learned to follow a loop over one
    (WI-nakur). These are the direct gates the list never had."""

    def test_every_mapped_value_is_a_registered_edge_type(self) -> None:
        known = all_edge_type_names()
        offenders = sorted({t for _flag, t in _RELATION_EDGE_TYPES} - known)
        assert offenders == [], (
            f"_RELATION_EDGE_TYPES mints edge types absent from the ADR-0023 "
            f"registry: {offenders}. Register them or fold the flag onto a "
            f"registered type."
        )

    def test_every_relationship_flag_is_mapped(self) -> None:
        """Totality over the wire format, so a flag cannot be dropped by
        omission: every boolean field of ``Relationship`` has an entry."""
        flags = {
            f.name for f in scip_pb2.Relationship.DESCRIPTOR.fields
            if f.type == f.TYPE_BOOL
        }
        assert flags == {flag for flag, _type in _RELATION_EDGE_TYPES}

    def test_the_gate_can_fail(self) -> None:
        """Positive control: the pre-fix map is rejected."""
        known = all_edge_type_names()
        pre_fix = [("is_type_definition", "has_type"), ("is_definition", "defined_by")]
        assert sorted({t for _f, t in pre_fix} - known) == ["defined_by", "has_type"]


def test_the_resolver_is_required() -> None:
    """No raw pass-through: omitting the resolver is a TypeError, not
    edges whose src is a SCIP symbol string that names no node."""
    with pytest.raises(TypeError):
        scip_index_to_edges(scip_pb2.Index(), run_id="test")  # type: ignore[call-arg]


def test_the_external_arm_answers_for_a_destination_and_never_for_a_source() -> None:
    """WI-gisun: an edge starts at a node. ``resolve_external_dst`` stands in
    for a related symbol the node resolver did not answer for; a carrier it
    did not answer for starts no edge."""
    impl, base = _type("impl"), _type("base")
    idx = _idx_with_relationship(src_symbol=impl, rel_symbol=base, is_implementation=True)
    asked: list[str] = []

    def external(symbol: str) -> str:
        asked.append(symbol)
        return f"stub:{symbol}"

    [e] = scip_index_to_edges(
        idx,
        resolve_symbol=lambda s, _doc: "impl-node" if s == impl else None,
        resolve_external_dst=external,
        run_id="test",
    )
    assert (e.src, e.dst, e.edge_type) == ("impl-node", f"stub:{base}", "extends")
    assert asked == [base]
    asked.clear()
    assert scip_index_to_edges(
        idx,
        resolve_symbol=lambda s, _doc: "base-node" if s == base else None,
        resolve_external_dst=external,
        run_id="test",
    ) == []
    assert asked == []
    [e] = scip_index_to_edges(idx, resolve_symbol=_raw, resolve_external_dst=external, run_id="test")
    assert e.dst == base and asked == []


# ---------------------------------------------------------------------------
# A type's heritage token is its implementation relationship, not a reference
# ---------------------------------------------------------------------------

_TS = "scip-typescript npm pkg 1.0.0 src/`main.ts`/"


def _occ(symbol: str, span: list[int], extent: "list[int] | None" = None,
         definition: bool = False) -> scip_pb2.Occurrence:
    return scip_pb2.Occurrence(
        symbol=symbol, range=span, enclosing_range=extent or [],
        symbol_roles=1 if definition else 0,
    )


def _heritage_index() -> scip_pb2.Index:
    """``class Impl implements Iface {`` (line 3), a field ``x: Iface`` with no
    extent (line 4), a method ``run`` naming ``Iface`` in its body (line 6),
    and ``class Empty`` / ``implements Iface {}`` over two lines (9 and 10).
    0-indexed SCIP lines."""
    iface, impl, empty = _TS + "Iface#", _TS + "Impl#", _TS + "Empty#"
    doc = scip_pb2.Document(
        language="typescript", relative_path="src/main.ts",
        occurrences=[
            _occ(iface, [0, 17, 22], [0, 0, 2, 1], definition=True),
            _occ(impl, [3, 13, 17], [3, 0, 8, 1], definition=True),
            _occ(iface, [3, 29, 34]),
            _occ(impl + "x.", [4, 2, 3], definition=True),
            _occ(iface, [4, 5, 10]),
            _occ(impl + "run().", [5, 2, 5], [5, 2, 7, 3], definition=True),
            _occ(iface, [6, 16, 21]),
            _occ(_TS + "broken#", [7, 0], definition=True),
            _occ(empty, [9, 13, 18], [9, 0, 10, 40], definition=True),
            _occ(iface, [10, 30, 35]),
        ],
        symbols=[
            scip_pb2.SymbolInformation(symbol=iface, kind=INTERFACE),
            scip_pb2.SymbolInformation(symbol=impl, relationships=[
                scip_pb2.Relationship(symbol=iface, is_implementation=True)]),
            scip_pb2.SymbolInformation(symbol=empty, relationships=[
                scip_pb2.Relationship(symbol=iface, is_implementation=True)]),
            scip_pb2.SymbolInformation(symbol=_TS + "Other#", relationships=[
                scip_pb2.Relationship(symbol=iface, is_implementation=True)]),
        ],
    )
    return scip_pb2.Index(documents=[doc])


def _both(index: scip_pb2.Index) -> list[Edge]:
    return (scip_index_to_edges(index, resolve_symbol=_raw, run_id="t")
            + scip_index_to_call_edges(index, resolve_symbol=_raw, run_id="t"))


def _short(edges: list[Edge]) -> list[tuple[str, str, str, int]]:
    return sorted((e.src[len(_TS):], e.edge_type, e.dst[len(_TS):], e.line) for e in edges)


def test_the_heritage_token_and_the_relationship_are_one_implements_edge() -> None:
    index = _heritage_index()
    before = _short(_both(index))
    # Reach: the shims report the heritage token twice, both on its line.
    assert ("Impl#", "implements", "Iface#", 4) in before
    assert ("Impl#", "references", "Iface#", 4) in before
    after = absorb_heritage_references(index, _both(index))
    assert _short(after) == sorted([
        # A header over two lines: the edge is on the NAME's line, where the
        # syntax arm puts it, so the merge pass reads one site.
        ("Empty#", "implements", "Iface#", 10),
        ("Impl#", "implements", "Iface#", 4),
        # The field's type sits after the first member: the class's own
        # reference, not its heritage (a field has no extent of its own).
        ("Impl#", "references", "Iface#", 5),
        # ``Other#`` has no Definition here: placed nowhere, it is no edge.
        # A member naming the interface is another relationship.
        ("Impl#run().", "references", "Iface#", 7),
    ])
    [moved] = [e for e in after if e.src == _TS + "Impl#" and e.edge_type == "implements"]
    assert moved.id == mint_edge_id(moved.src, moved.dst, "implements", 4)


def test_without_a_relationship_a_heritage_token_stays_a_reference() -> None:
    """Control: ``interface IDerived extends IBase`` has no Relationship in
    scip-typescript's index; nothing is there to absorb the token into."""
    index = _heritage_index()
    for info in index.documents[0].symbols:
        del info.relationships[:]
    after = absorb_heritage_references(index, _both(index))
    assert ("Impl#", "references", "Iface#", 4) in _short(after)
    assert not [e for e in after if e.edge_type == "implements"]


# ---------------------------------------------------------------------------
# With the source text, the heritage keyword names the relationship
# ---------------------------------------------------------------------------

_SOURCE = [
    "class Impl extends Shape implements Iface<Arg> {",
    "  x = 1;",
    "}",
    "interface Sub<T extends Arg> extends Iface<(a: Arg) => Arg>, Other {}",
    "class Mixed extends mixin(Shape) {}",
    "class Klass implements Shape {}",
    "class Named extends ns.Deep {}",
]


def _at(line: int, word: str, nth: int = 0) -> list[int]:
    column = -1
    for _ in range(nth + 1):
        column = _SOURCE[line].index(word, column + 1)
    return [line, column, column + len(word)]


def _keyword_index() -> scip_pb2.Index:
    """``_SOURCE`` as scip-typescript indexes it: a Relationship for each
    class's heritage, none for the interface's."""
    impl, shape, iface, arg = _TS + "Impl#", _TS + "Shape#", _TS + "Iface#", _TS + "Arg#"
    sub, other, mixed, klass = _TS + "Sub#", _TS + "Other#", _TS + "Mixed#", _TS + "Klass#"
    mixin = _TS + "mixin()."
    named, namespace, deep = _TS + "Named#", _TS + "ns.", _TS + "ns.Deep#"
    doc = scip_pb2.Document(
        language="typescript", relative_path="src/main.ts",
        occurrences=[
            _occ(impl, _at(0, "Impl"), [0, 0, 2, 1], definition=True),
            _occ(shape, _at(0, "Shape")),
            _occ(iface, _at(0, "Iface")),
            _occ(arg, _at(0, "Arg")),
            _occ(impl + "x.", [1, 2, 3], definition=True),
            _occ(sub, _at(3, "Sub"), [3, 0, 3, len(_SOURCE[3])], definition=True),
            _occ(arg, _at(3, "Arg")),
            _occ(iface, _at(3, "Iface")),
            _occ(arg, _at(3, "Arg", 1)),
            _occ(arg, _at(3, "Arg", 2)),
            _occ(other, _at(3, "Other")),
            _occ(mixed, _at(4, "Mixed"), [4, 0, 4, len(_SOURCE[4])], definition=True),
            _occ(mixin, _at(4, "mixin")),
            _occ(shape, _at(4, "Shape")),
            _occ(klass, _at(5, "Klass"), [5, 0, 5, len(_SOURCE[5])], definition=True),
            _occ(shape, _at(5, "Shape")),
            _occ(named, _at(6, "Named"), [6, 0, 6, len(_SOURCE[6])], definition=True),
            _occ(namespace, _at(6, "ns")),
            _occ(deep, _at(6, "Deep")),
        ],
        symbols=[
            scip_pb2.SymbolInformation(symbol=shape, kind=CLASS),
            scip_pb2.SymbolInformation(symbol=iface, kind=INTERFACE),
            scip_pb2.SymbolInformation(symbol=other, kind=INTERFACE),
            scip_pb2.SymbolInformation(symbol=sub, kind=INTERFACE),
            scip_pb2.SymbolInformation(symbol=impl, kind=CLASS, relationships=[
                scip_pb2.Relationship(symbol=shape, is_implementation=True),
                scip_pb2.Relationship(symbol=iface, is_implementation=True)]),
            # TypeScript lets a class implement a class: the kind says
            # extends, the keyword says implements.
            scip_pb2.SymbolInformation(symbol=klass, kind=CLASS, relationships=[
                scip_pb2.Relationship(symbol=shape, is_implementation=True)]),
            scip_pb2.SymbolInformation(symbol=named, kind=CLASS, relationships=[
                scip_pb2.Relationship(symbol=deep, is_implementation=True)]),
        ],
    )
    return scip_pb2.Index(documents=[doc])


def _lines(document: str) -> "list[str] | None":
    return list(_SOURCE) if document == "src/main.ts" else None


class TestTheHeritageKeyword:
    def test_the_keyword_types_each_token_and_nested_tokens_stay_references(self) -> None:
        index = _keyword_index()
        after = absorb_heritage_references(index, _both(index), lines_of=_lines)
        shapes = [s for s in _short(after) if s[1] in ("extends", "implements", "references")]
        assert shapes == sorted([
            ("Impl#", "extends", "Shape#", 1),
            ("Impl#", "implements", "Iface#", 1),
            ("Impl#", "references", "Arg#", 1),          # a type argument
            ("Klass#", "implements", "Shape#", 6),       # the keyword, not the kind
            ("Mixed#", "references", "Shape#", 5),       # a call's argument
            ("Named#", "extends", "ns.Deep#", 7),
            ("Named#", "references", "ns.", 7),          # a namespace is no type
            # No Relationship: the interface's own heritage tokens become extends.
            ("Sub#", "extends", "Iface#", 4),
            ("Sub#", "extends", "Other#", 4),
            # A constraint and a function type's parameter and result: one
            # reference per token, as the occurrence shim writes them.
            ("Sub#", "references", "Arg#", 4),
            ("Sub#", "references", "Arg#", 4),
            ("Sub#", "references", "Arg#", 4),
        ])
        [sub_iface] = [e for e in after if e.src == _TS + "Sub#" and e.dst == _TS + "Iface#"]
        assert sub_iface.id == mint_edge_id(sub_iface.src, sub_iface.dst, "extends", 4)
        assert not [e for e in after if e.src == _TS + "Mixed#" and e.edge_type == "extends"]

    def test_without_the_text_the_kind_decides_and_the_interface_keeps_references(self) -> None:
        index = _keyword_index()
        shapes = _short(absorb_heritage_references(index, _both(index)))
        assert ("Klass#", "extends", "Shape#", 6) in shapes
        assert ("Sub#", "references", "Iface#", 4) in shapes
        assert not [s for s in shapes if s[0] == "Sub#" and s[1] == "extends"]

    def test_an_unreadable_file_is_the_same_as_no_text(self) -> None:
        index = _keyword_index()
        shapes = _short(absorb_heritage_references(index, _both(index), lines_of=lambda _d: None))
        assert ("Sub#", "references", "Iface#", 4) in shapes


def test_the_header_text_is_none_past_the_end_of_the_file() -> None:
    from hypergumbo_core.scip.edges import _header_text, _heritage_keyword

    assert _header_text(["a"], (0, 0), (3, 0)) is None
    assert _heritage_keyword(None) == ""
    assert _header_text(["class A", "  extends B {"], (0, 6), (1, 10)) == "A\n  extends "
    assert _heritage_keyword("A\n  extends ") == "extends"
    assert _heritage_keyword("A<T") is None
    # A keyword inside the type parameters is not the header's own.
    assert _heritage_keyword("Sub<T extends Arg> ") is None


def test_a_type_parameter_is_part_of_the_header_not_a_member() -> None:
    """``interface Sub<T extends Arg> extends Iface<...>, Other {}`` with the
    Definition scip-typescript writes for ``T`` (``Sub#[T]``): the heritage
    runs to the first MEMBER, and a type parameter is none, so ``Iface`` and
    ``Other`` stay ``extends``. The control is the same index without ``T``
    (the class above)."""
    index = _keyword_index()
    occurrences = index.documents[0].occurrences
    sub = _TS + "Sub#"
    at = next(i for i, o in enumerate(occurrences) if o.symbol == sub) + 1
    occurrences.insert(at, _occ(sub + "[T]", _at(3, "T"), definition=True))
    # Reach: the type parameter's Definition precedes the heritage tokens.
    assert [o.symbol for o in occurrences][at] == sub + "[T]"
    shapes = _short(absorb_heritage_references(index, _both(index), lines_of=_lines))
    assert ("Sub#", "extends", "Iface#", 4) in shapes
    assert ("Sub#", "extends", "Other#", 4) in shapes
