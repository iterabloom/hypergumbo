# SPDX-License-Identifier: AGPL-3.0-or-later
"""SCIP ``Index`` → hypergumbo ``Edge`` translation shim (WI-mafut Phase 2 Slice C).

This module turns ``SymbolInformation.relationships`` entries on a parsed
SCIP Index into hypergumbo :class:`~hypergumbo_core.ir.Edge` objects. It
sits alongside :mod:`hypergumbo_core.scip.index` (which handles the
Symbol side) and reads the same parsed index — the two functions are
deliberately split so callers can run either independently.

It also holds :func:`absorb_heritage_references`, a pass over the combined
output of :func:`scip_index_to_edges` and :mod:`.calls` that the
scip-typescript and scip-python translations run (scip-java's does not).
SCIP reports a supertype named in a type's heritage twice, as a
Relationship and as a reference Occurrence. The pass reads each
Document's occurrences to find the references after the type's name and
before its first member's Definition, drops such a ``references`` edge
when the type has an ``implements`` / ``extends`` relationship edge to the
same target, and puts that relationship edge on the line of the type's
name, its id re-minted. Given the source text, the keyword
before the token names the relationship, and a heritage token naming a
type with no relationship to absorb it becomes that keyword's edge
itself. The scope bullets below are about :func:`scip_index_to_edges`.

Scope pinned in Slice C:

* :func:`scip_index_to_edges` consumes only
  ``SymbolInformation.relationships``. Occurrence-level
  refs (non-``Definition`` ``Occurrence`` entries, which conceptually
  represent call / read / write sites) are **not** turned into edges by
  this shim. Converting a ref occurrence to a call-graph edge requires
  resolving the *enclosing* symbol that contains the occurrence span.
  That resolution is owned by ``calls.py`` (Slice D, WI-kopav, done);
  it walks each Document's ``Occurrence`` list and attributes each
  non-Definition occurrence to the innermost Definition whose extent
  contains it — the Definition's ``enclosing_range`` when the emitter
  populated it (rust-analyzer does, on every Definition), else its
  ``range``. An earlier version of this paragraph said
  ``enclosing_range`` "is rarely populated in practice"; that was
  false for rust-analyzer and cost every SCIP edge its caller
  (INV-mofiv). Keeping Slice C narrow means this shim is a pure,
  deterministic projection of explicit SCIP relationships, which is
  easy to test and review.

* Per WI-zakub §1, rust-analyzer leaves ``relationships`` empty; its
  trait-dispatch information lives inside the SCIP symbol string's
  descriptor chain. Nothing reconstructs those yet: WI-duzul closed
  without a decoder for the ``impl#[T][Trait]method()`` suffix.

Edge direction convention:

    edge.src = the enclosing SymbolInformation.symbol
    edge.dst = the related Relationship.symbol

So ``X implements Y`` becomes ``src=X, dst=Y, edge_type="implements"``,
matching how most hypergumbo linkers emit ``dispatches_to`` /
``implements`` edges.

SCIP ``Relationship`` → edge type map:

* ``is_implementation=True`` → ``overrides`` when both endpoints are METHOD
  descriptors (``name().``); between two TYPE descriptors (``Name#``),
  ``implements`` when a type not declared an interface is related to one
  declared an interface (``SymbolInformation.kind``), else ``extends``; any
  other pair, ``implements``
* ``is_reference=True`` → ``references``, unless ``is_implementation`` is
  set on the same Relationship
* ``is_type_definition=True`` → ``references``
* ``is_definition=True`` → ``references``

Every value is a registered ADR-0023 edge type (INV-dahuh). The two
navigation flags SCIP adds beside ``is_reference`` -- "go to type
definition" (X's type is Y) and "go to definition" (Y is where X is
defined: SCIP relates a symbol with no definition of its own to the one
that has it, never to itself) -- are both a symbol referring to another by
name without invoking it, which is what ``references`` names; it is also
how the TypeScript analyzer already carries a type reference
(``references`` + ``ast_type_ref``). The flag that produced an edge stays
on ``meta["scip_relationship_flag"]``, so the distinction is kept where
ADR-0023 puts endpoint-independent detail. They were ``has_type`` and
``defined_by``, which no registry declared and no consumer had a case
for; the list-of-tuples indirection hid them from every gate until the
producer gates learned to follow it (WI-nakur). No measured run has ever
produced either flag: rust-analyzer leaves ``relationships`` empty,
scip-python's observed relationships are ``is_implementation`` only, and
the recorded scip-typescript and scip-java indexes carry
``is_implementation`` and ``is_reference`` only.

Flags on the same Relationship entry fan out to one Edge per DISTINCT
edge type, in the order of :data:`_RELATION_EDGE_TYPES`: a relationship
with both ``is_reference`` and ``is_type_definition`` set yields one
``references`` edge (flag ``is_reference``), since a second would repeat
its id (src, dst, type, line). Two flags do not fan out. ``is_reference``
beside ``is_implementation`` yields nothing of its own: scip.proto defines
``is_reference`` as "include the target in Find references", a navigation
hint and not a reference the source makes in code, and scip-typescript sets
it on every method implementation (``MyService#run(). -> IService#run().``),
so reading it as a reference put ``implements`` and ``references`` on one
pair from one relationship. And an implementation whose two endpoints are
both METHOD descriptors is ``overrides``, the registry's method-level
relationship: ``implements`` is type-level and belongs to the class is-a
family (``edge_types.INHERITANCE_EDGE_TYPES``) that ancestry walks follow.
A Relationship with no flag set produces
nothing (legal but uninformative per the SCIP spec). Self-relationships (``src == dst``)
are dropped because downstream rank / slice code treats them as noise.
A Relationship touching a local symbol (``local <id>``) at either end
produces nothing (WI-jikok / INV-kukiz): :mod:`.index` does not mint
locals, so the edge would name an endpoint no Symbol carries. The same
predicate guards :mod:`.calls`; rust-analyzer leaves ``relationships``
empty, so this arm is a contract for the other SCIP emitters.

Line:

A Relationship carries no position; the record that states it does. Every
edge is on the line of its SOURCE record's own Definition occurrence (the
one :func:`.index.placed_definitions` pairs with the record, where the
edge's source node is minted), 1-indexed: the line the type or method is
named on. That is the line the syntax arms give the same edge, which the
merge pass needs to read two producers' accounts of one relationship as one
site (``analyze/merge_producers``, ``_second_accounts``). The TypeScript and
Python arms put ``extends`` / ``implements`` on the type's span start, which
is its name's line on decorated, documented and multi-line declarations (a
decorator or a comment above it is not in the span, and the name is on the
header's first line); Solidity, the one syntax producer of ``overrides``,
puts it on the overriding method's first line, its name's. The Java arm
puts a heritage edge on its token's line, which is the name's when the
header is on one line and a later line when ``extends`` / ``implements``
starts a line of its own: that case stays two sites.

A record with no Definition of its own in its Document is placed nowhere:
:mod:`.index` mints no node from it, and its relationships are written as
no edge, never as one on line 0 (``docs/schema.json``: an edge's ``line``
is at least 1). SCIP lists a symbol's record in the Document that defines
it, so the record there states the relationship and gives it its place; a
Definition whose ``range`` is not 3 or 4 integers is no place either. No
recorded index holds either case (0 of the 29 relationships of the eight
committed recordings).

Symbol resolution:

Every endpoint goes through the caller's ``resolve_symbol(symbol,
document)``, which maps a SCIP symbol string, given the ``relative_path``
of the Document the SymbolInformation sits in (a moniker can name records
in several Documents, INV-sipod; see :mod:`.resolve`), to a hypergumbo
``Symbol.id`` (Slice B's ``Symbol.meta["scip_symbol"]`` holds the raw
string; ``stable_id`` its sha256). If it returns ``None`` for either
endpoint, the Edge is dropped rather than emitted with a partial / raw
endpoint. The resolver is REQUIRED: the shim used to pass the raw SCIP
symbol through when it was omitted, and an edge whose src is a SCIP
symbol string names no node (WI-tatop, ahead of typing ``Edge.src`` as a
node id). A test that wants the raw strings passes an identity resolver.
A source whose moniker the Document defines more than once is also told
``defined_at``, the Definition :mod:`.index` placed that record at
(``placed_definitions``), so the edge starts at that record's node
(WI-pukar). A destination names a moniker only, so several local records
of it stay ambiguous.

The resolver answers in-repo only and returns a ``NodeId`` (an edge's src is
one, WI-gisun). A caller with an external arm (scip-python's unresolved
callee ids) passes it as ``resolve_external_dst``, which is asked about a
DESTINATION the resolver returned ``None`` for and never about a source.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import replace
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..edge_types import INHERITANCE_EDGE_TYPES
from ..ir import Edge, mint_edge_id
from ._generated import scip_pb2
from .calls import (
    _ROLE_DEFINITION, _definition_extent, _is_type, _parse_range, type_body_starts,
)
from .descriptor import DescriptorKind, is_local_symbol, parse_scip_symbol
from .index import definition_count, placed_definitions
from .resolve import (
    ExternalDstResolver, NodeResolver, defined_at, resolve_dst, resolve_node,
)


_RELATION_EDGE_TYPES: "list[tuple[str, str]]" = [
    ("is_implementation", "implements"),
    ("is_reference", "references"),
    ("is_type_definition", "references"),
    ("is_definition", "references"),
]

#: The generated protobuf module carries no type information for its enums.
_pb: Any = scip_pb2
_INTERFACE: int = _pb.SymbolInformation.Kind.Value("Interface")

_SCIP_EVIDENCE_TYPE = "scip_relationship"
_SCIP_EDGE_CONFIDENCE = 0.9  # Explicit SCIP relationship from the upstream indexer


def _is_method(symbol: str) -> bool:
    """Whether ``symbol``'s leaf descriptor is a METHOD (``name().``)."""
    try:
        return parse_scip_symbol(symbol).descriptors[-1].kind is DescriptorKind.METHOD
    except ValueError:  # a malformed symbol names no method
        return False


def _both_methods(src: str, dst: str) -> bool:
    """An implementation between two METHOD descriptors is an override."""
    return _is_method(src) and _is_method(dst)


def _declared_kinds(index: Any) -> Dict[str, int]:
    """Every symbol's declared ``SymbolInformation.kind``, where one is set."""
    kinds: Dict[str, int] = {}
    for info in index.external_symbols:
        if info.kind:
            kinds[info.symbol] = info.kind
    for doc in index.documents:
        for info in doc.symbols:
            if info.kind:
                kinds[info.symbol] = info.kind
    return kinds


def _type_relationship(src: str, dst: str, kinds: Dict[str, int]) -> str:
    """The is-a relationship between two types an implementation states.

    ``implements`` only when a type not declared an interface is related to
    one declared an interface; every other pair is ``extends``. SCIP has one
    flag for both: scip-typescript sets ``is_implementation`` on ``class A
    extends B`` as on ``class A implements I``, and scip-python on every base
    class. The KIND decides, read from the index, not the syntax arm: the
    merge pass runs after this translation and the syntax arm's records are
    not at hand here. scip-typescript declares no kind, and its translation
    fills each from the hover text the compiler writes (``class B``,
    ``interface I``) before this runs; scip-python declares none either, and
    Python has no interfaces, so every base class is ``extends`` -- the
    word both syntax arms use. A heritage token's own keyword overrides this
    where the source text is at hand (:func:`absorb_heritage_references`).
    """
    if kinds.get(dst) == _INTERFACE and kinds.get(src) != _INTERFACE:
        return "implements"
    return "extends"


def scip_index_to_edges(
    index: scip_pb2.Index,
    *,
    resolve_symbol: NodeResolver,
    run_id: str,
    resolve_external_dst: Optional[ExternalDstResolver] = None,
) -> List[Edge]:
    """Emit hypergumbo ``Edge`` objects from a parsed SCIP ``Index``.

    Only ``SymbolInformation.relationships`` is consumed; see module
    docstring for the scope boundary.

    Args:
        index: A parsed ``scip_pb2.Index``.
        resolve_symbol: Maps a SCIP symbol string and the Document it is
            read in to a hypergumbo Symbol ID; the Edge is dropped if it
            returns ``None`` for either endpoint.

    Returns:
        A list of ``Edge`` objects. Order follows the document /
        relationship / flag order in the input Index; callers that care
        about stability should rely on that ordering, not on sets.
    """
    out: List[Edge] = []
    kinds = _declared_kinds(index)
    for doc in index.documents:
        # A symbol defined here more than once names its record by where
        # :mod:`.index` placed it (resolve.py, rule 2; WI-pukar).
        counts = definition_count(doc)
        for sym_info, placed in zip(doc.symbols, placed_definitions(doc), strict=True):
            src_raw = sym_info.symbol
            if is_local_symbol(src_raw):
                continue
            # The record's relationships are written where it is declared:
            # its own Definition. A record with none is placed nowhere, and
            # its relationships are written as no edge (module docstring,
            # "Line").
            if placed is None:
                continue
            name = _parse_range(list(placed.range))
            if name is None:
                continue
            line = name[0] + 1
            src_resolved = resolve_node(
                resolve_symbol, src_raw, doc.relative_path,
                defined_at(placed.range) if counts.get(src_raw, 0) > 1 else None,
            )
            if src_resolved is None:
                continue
            for rel in sym_info.relationships:
                dst_raw = rel.symbol
                if dst_raw == src_raw or is_local_symbol(dst_raw):
                    continue
                dst_resolved = resolve_dst(
                    dst_raw, doc.relative_path, resolve_symbol, resolve_external_dst,
                )
                if dst_resolved is None:
                    continue
                emitted: set[str] = set()
                for flag_name, edge_type in _RELATION_EDGE_TYPES:
                    if not getattr(rel, flag_name, False) or edge_type in emitted:
                        continue
                    if flag_name == "is_reference" and rel.is_implementation:
                        continue  # "list it in Find references", not a reference
                    emitted.add(edge_type)
                    if flag_name == "is_implementation" and _both_methods(src_raw, dst_raw):
                        edge_type = "overrides"
                    elif flag_name == "is_implementation" and _is_type(src_raw) and _is_type(dst_raw):
                        edge_type = _type_relationship(src_raw, dst_raw, kinds)
                    out.append(Edge.create(
                        src=src_resolved,
                        dst=dst_resolved,
                        edge_type=edge_type,
                        line=line,
                        origin="scip",
                        evidence_type=_SCIP_EVIDENCE_TYPE,
                        confidence=_SCIP_EDGE_CONFIDENCE,
                        meta={
                            "scip_src_symbol": src_raw,
                            "scip_dst_symbol": dst_raw,
                            "scip_relationship_flag": flag_name,
                        },
                        origin_run_id=run_id,
                    ))
    return out



#: A source file's lines, or ``None`` when it cannot be read.
LinesOf = Callable[[str], Optional[List[str]]]

#: One heritage token: (type symbol, named symbol, 1-indexed token line) ->
#: the type's 1-indexed NAME line and the token's keyword (see
#: :func:`_heritage_keyword`), in occurrence order.
_Heritage = Dict[Tuple[str, str, int], List[Tuple[int, Optional[str]]]]

_HERITAGE_TOKENS = re.compile(r"[<>()\[\]]|\b(?:extends|implements)\b")


def _header_text(lines: List[str], start: Tuple[int, int], token: Tuple[int, int]) -> Optional[str]:
    """The source from a type's name to a heritage token (0-indexed positions)."""
    if not 0 <= start[0] <= token[0] < len(lines):
        return None
    if start[0] == token[0]:
        return lines[start[0]][start[1]:token[1]]
    return "\n".join([lines[start[0]][start[1]:], *lines[start[0] + 1:token[0]],
                      lines[token[0]][:token[1]]])


def _heritage_keyword(text: Optional[str]) -> Optional[str]:
    """The keyword a heritage token follows at the header's own level.

    ``""`` when the text is not at hand; ``None`` when the token is nested
    (a type argument ``I<K>``, a constraint ``<T extends J>``, a call's
    argument ``mixin(B)``) or follows no keyword; else ``extends`` or
    ``implements``. Brackets are counted on the text between the type's
    name and the token, with ``=>`` set aside (a function type's arrow).
    Columns are SCIP's UTF-16 units read as code points: a character outside
    the Basic Multilingual Plane earlier on the token's line moves it by one.
    """
    if text is None:
        return ""
    depth, keyword = 0, None
    for found in _HERITAGE_TOKENS.finditer(text.replace("=>", "  ")):
        token = found.group(0)
        if token in "<([":
            depth += 1
        elif token in ">)]":
            depth -= 1
        elif depth == 0:
            keyword = token
    return keyword if depth == 0 else None


def _heritage_occurrences(index: Any, lines_of: Optional[LinesOf]) -> _Heritage:
    """The references a type's HERITAGE makes: those after the type's name
    and before its body (``class A extends B implements C {``), which starts
    at its first member's Definition (:func:`.calls.type_body_starts`)."""
    found: _Heritage = defaultdict(list)
    for doc in index.documents:
        lines = lines_of(doc.relative_path) if lines_of is not None else None
        defs: "list[Tuple[str, Tuple[int, int], Tuple[int, int, int, int]]]" = []
        for occ in doc.occurrences:
            if not occ.symbol_roles & _ROLE_DEFINITION or is_local_symbol(occ.symbol):
                continue
            name = _parse_range(list(occ.range))
            extent = _definition_extent(occ)
            if name is None or extent is None:
                continue
            defs.append((occ.symbol, (name[0], name[1]), extent))
        bodies = type_body_starts(defs)
        for at, (owner, start, extent) in enumerate(defs):
            if not _is_type(owner):
                continue
            end = bodies.get(at, (extent[2], extent[3]))
            for occ in doc.occurrences:
                if occ.symbol_roles & _ROLE_DEFINITION or is_local_symbol(occ.symbol):
                    continue
                ref = _parse_range(list(occ.range))
                if ref is not None and start <= (ref[0], ref[1]) < end:
                    keyword = _heritage_keyword(
                        _header_text(lines, start, (ref[0], ref[1]))
                        if lines is not None else None)
                    found[(owner, occ.symbol, ref[0] + 1)].append((start[0] + 1, keyword))
    return found


def absorb_heritage_references(
    index: scip_pb2.Index, edges: List[Edge], *, lines_of: Optional[LinesOf] = None,
) -> List[Edge]:
    """Make a type's heritage token one edge: its is-a relationship.

    ``class MyService implements IService`` names ``IService`` once, and SCIP
    reports it twice: as the Relationship :func:`scip_index_to_edges` turns
    into ``implements`` or ``extends`` (on the line of the type's name), and as
    an Occurrence :func:`.calls.scip_index_to_call_edges` attributes to the
    class as ``references`` (the class is the innermost Definition around
    it). One token is one edge. A ``references`` occurrence edge is absorbed
    into the relationship edge on the same endpoints ONLY when its source is
    the type itself, not a member, and its token lies in the type's heritage
    (after the type's name, before its first member's Definition). The kept
    edge is on the line of the TYPE'S NAME whose header holds the token, and
    the id is re-minted by the producer's rule. The name's line, not the
    token's: the TypeScript syntax
    arm puts a heritage edge on the declaration's line, and the merge pass
    reads two producers' edges as one site only on one line. On a header
    written over several lines (``class MyService`` / ``extends Base`` /
    ``implements IService {``) the token's line would be a second site of one
    declaration; the name's line is the syntax arm's on every shape measured
    (one line, several lines, decorated, documented, one-liner).

    With ``lines_of`` (the source text), the keyword the token follows names
    the relationship, over the kind rule of :func:`_type_relationship`: TS
    lets a class ``implements`` a class. And a heritage token with no
    Relationship to absorb it -- scip-typescript writes none for ``interface
    IDerived extends IBase`` -- becomes that keyword's edge itself, at the
    name's line, when it names a TYPE at the header's own level; a type
    argument (``extends Base<Arg>``), a constraint (``<T extends Arg>``) or a
    call's argument stays a reference. Without the text, such a token stays
    a reference. A reference to the same type from a member (a field typed
    ``IService``, a ``super.run()`` call) is another relationship and stays.
    Runs on the two shims' combined output, after both; returns the edges
    kept, in order.
    """
    heritage = _heritage_occurrences(index, lines_of)
    relationships = {
        (edge.src, edge.dst, (edge.meta or {}).get("scip_src_symbol"),
         (edge.meta or {}).get("scip_dst_symbol")): at
        for at, edge in enumerate(edges)
        # The relationship edges between types, read from the inheritance
        # family's registry (this importer writes implements and extends).
        if edge.edge_type in INHERITANCE_EDGE_TYPES and edge.evidence_type == _SCIP_EVIDENCE_TYPE
    }
    absorbed: set[int] = set()
    placed: "dict[int, Tuple[int, Optional[str]]]" = {}
    for at, edge in enumerate(edges):
        if edge.edge_type != "references" or edge.evidence_type == _SCIP_EVIDENCE_TYPE:
            continue
        meta = edge.meta or {}
        owner, named = meta.get("scip_src_symbol"), meta.get("scip_dst_symbol")
        tokens = heritage.get((str(owner), str(named), edge.line))
        if not tokens:
            continue
        name_line, keyword = tokens.pop(0)
        target = relationships.get((edge.src, edge.dst, owner, named))
        if target is not None:
            absorbed.add(at)
            placed.setdefault(target, (name_line, keyword or None))
        elif keyword and _is_type(str(named)):
            placed[at] = (name_line, keyword)
    kept: List[Edge] = []
    for at, edge in enumerate(edges):
        if at in absorbed:
            continue
        if at in placed:
            line, keyword = placed[at]
            edge_type = keyword or edge.edge_type
            edge = replace(
                edge, line=line, edge_type=edge_type,
                id=mint_edge_id(edge.src, edge.dst, edge_type, line),
            )
        kept.append(edge)
    return kept
