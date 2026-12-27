# SPDX-License-Identifier: AGPL-3.0-or-later
"""SCIP ``Occurrence`` → hypergumbo call-edge translation shim.

This module emits hypergumbo ``Edge``
objects for non-``Definition`` ``Occurrence`` entries — references,
reads, writes, and other "this symbol appears at this span" signals.
Each such occurrence is attributed to its enclosing Definition, so a
downstream slice / reachability / dead-code pass can see the edge
``caller → callee`` even when the upstream language has no static
call graph of its own.

Its siblings are :mod:`.index` (Index → Symbol) and :mod:`.edges`
(Relationship → Edge). This one walks the
``Occurrence`` list of each Document, finds the enclosing
``Definition``-role Occurrence for every non-Definition Occurrence via
span containment, and emits an Edge from the enclosing definition's
symbol to the occurrence's symbol.

Enclosure resolution:

* For each non-Definition Occurrence O in a Document, we iterate the
  Document's Definition Occurrences and keep every one whose EXTENT
  fully contains O's span (start ≤ O.start and end ≥ O.end on both
  the line and column axes). We then pick the *innermost* — smallest
  span area, measured as ``(end_line - start_line, end_col - start_col)``
  on a lexicographic comparison — and break ties by document order so the
  result is deterministic without depending on the protobuf parser's
  iteration stability for equal keys.

* A Definition's EXTENT is its ``enclosing_range`` when the emitter
  populated it, else its ``range`` (``_definition_extent``). The two
  are different things: ``range`` is where the symbol's NAME is,
  ``enclosing_range`` is where the whole item is. rust-analyzer's
  Definition ``range`` is the identifier token — one line — so with
  ``range`` alone no reference inside a function body is inside a
  function, and the only Definition that contains anything is the
  document's ``crate/`` namespace spanning the whole file: every edge
  would be sourced from a namespace, none from a callable (INV-mofiv).
  rust-analyzer 1.94.0 populates ``enclosing_range`` on its Definition
  occurrences with exactly the item range (``increment``:
  range=[13,11,20], enclosing_range=[13,4,16,5]). Emitters that leave
  it empty keep the ``range`` behaviour. ``Symbol.span`` in
  :mod:`.index` is deliberately NOT moved to ``enclosing_range`` here:
  that makes the rust.py stable_id parity helper match, and the
  within-file collision splitter would then re-mint the SCIP record
  as a second site — a ruling WI-gojum owns.

* Occurrences whose enclosing Definition cannot be found (module-top-
  level statements, imports at file scope, or occurrences that precede
  the first Definition in the Document) are skipped silently.
  Attributing them to a phantom caller — say, the first Definition in
  document order — would introduce false edges that slice / rank code
  cannot distinguish from genuine call graph.

* A producer that asks (``namespaces_enclose=False``) has no NAMESPACE
  Definition (a descriptor ending ``/``: a file, a module, a TypeScript
  ``namespace``) taken as an encloser. scip-typescript gives each file's
  namespace an extent over the whole file, so it is the innermost encloser
  of every reference in top-level code; a namespace is no caller, and the
  reference is skipped as it is where nothing encloses it (scip-python's
  module symbol has no extent, so its module-level references were never
  attributed). Producers that do not ask keep their attribution.

* A producer that asks (``types_enclose_members=False``) has no TYPE
  Definition (``Name#``: a class, an interface, an enum, a type alias) taken
  as the encloser of a reference in the type's BODY: at or after its first
  member's Definition (:func:`type_body_starts`). A reference there sits in a
  member, and when no member's extent contains it, it sits in a member the
  index gives no extent for. scip-typescript gives none to a field, an
  accessor, a signature or an enum member, so the type of ``inner: IService``
  and the calls in a getter's body or a class-field arrow were the class's
  own. Where that member ends the index does not say (the next member's
  decorators and modifiers come before its name), so the reference is not
  credited to the member either: it is skipped, as one nothing encloses is.
  The type keeps its header, the tokens before its first member (its
  heritage, its decorators, its type parameters' constraints), which
  :func:`.edges.absorb_heritage_references` reads. Only for a producer whose
  type bodies hold nothing but members: a Python class body holds statements
  of its own, and a Rust item has an extent for every member.

* Definition occurrences themselves do not emit edges. A Definition is
  the introduction of a symbol, not a reference to it.

* Occurrences of a local symbol (``local <id>``) emit nothing, and a
  local's Definition is never a candidate encloser (WI-jikok /
  INV-kukiz). :mod:`.index` does not mint locals — the id is
  document-scoped, so the same string is a different binding in every
  file — and an edge naming one would name an endpoint no Symbol
  carries. A resolver would drop it anyway; the filter here makes an
  identity resolver (a test reading the raw strings) tell the same truth.

* Self-edges (enclosing symbol == occurrence symbol) are dropped as
  noise. Recursive calls in particular show up here — rank / slice
  code treats self-edges as uninformative, and the AST analyzer for
  Python / Rust / etc. already emits recursive-call edges via its own
  path when needed.

Edge shape:

* ``edge_type`` is decided by the TARGET's declared kind (WI-zapuk,
  ADR-0057 §7): a reference whose target the producer declares callable
  (``SymbolInformation.kind`` in Function, Method, StaticMethod,
  TraitMethod, AbstractMethod, ProtocolMethod, PureVirtualMethod,
  Constructor) is ``calls``; a reference to a target with any other
  declared kind is ``references``. When the emitter left the target's
  kind unset (scip-python 0.6.6 declares ``kind == 0`` on every symbol),
  the SCIP descriptor decides instead (``_descriptor_says_callable``,
  WI-nanom): a target whose leaf descriptor is METHOD (``name().``) is
  ``calls``, any other is ``references``. A declared kind always wins.
  Labelling every occurrence edge ``references`` instead would leave the
  merge pass nothing to fold: the tree-sitter arm labels the same call
  sites ``calls``, and ``edge_key = (src, dst, edge_type)``.
  ``Occurrence.symbol_roles`` cannot decide instead: rust-analyzer 1.94.0
  leaves it ``0`` on reference occurrences, so there is nothing there to
  map. The bitfield
  is still preserved in ``meta["symbol_roles"]``, and NO read / write
  edge type is minted from it: no recorded producer sets those bits
  yet, and a mapping nothing exercises is a claim (ADR-0057 §12). What
  this rule over-claims: a callable referenced as a VALUE (a function
  passed to ``.map``) is ``calls`` too — SCIP carries no call-position
  signal — which is why the confidence below stays at the
  occurrence-ref level rather than rising to a syntactic call's.

* ``evidence_type="scip_occurrence_ref"`` distinguishes these edges
  from :mod:`.edges`' ``scip_relationship`` edges so the bakeoff-reflect
  prompt and downstream diagnostics can tell explicit SCIP
  relationships apart from span-enclosed references.

* ``meta["callee_token"]`` — where the reference's token starts, as
  ``[line, column]`` (line 1-indexed, column in UTF-8 bytes): stamped on a
  ``calls`` edge only when the caller passes ``site_position``, the
  function that turns a Document position into that unit. The SCIP
  ``range`` is in whatever unit the emitter counts (scip-typescript counts
  UTF-16 code units and leaves ``position_encoding`` unset), so only the
  producer's own translation can say what a column is in bytes; an
  emitter that does not ask keeps its edges as they were.

* Confidence 0.85 — explicit SCIP-indexer data, but the span-enclosure
  heuristic is a layer of indirection compared to :mod:`.edges`' direct
  relationship emission, so the floor is slightly lower.

Symbol resolution contract matches :mod:`hypergumbo_core.scip.edges`:
the REQUIRED ``resolve_symbol(symbol, document)`` callable maps either
endpoint, given the occurrence's Document (INV-sipod), to a node id;
returning ``None`` for either endpoint drops the edge, preventing
half-resolved artefacts in the output. There is no raw pass-through: an
edge whose src is a SCIP symbol string names no node (WI-tatop). The
optional ``resolve_external_dst`` is consulted for a destination only, as in
:mod:`.edges`.

One rule goes beyond :mod:`.edges`. When the Document defines a symbol
more than once, an endpoint naming it is told ``defined_at``, the position
of the Definition it means, at the destination too. The source is the
enclosing Definition. The destination is the Definition the reference
sees by lexical scope (``visible_definition``): the innermost scope that
contains the reference and holds one of the symbol's Definitions. Where
two Definitions are visible in one scope, the destination is told nothing
and stays ambiguous.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .. import resolved_by
from ..ir import Edge
from ._generated import scip_pb2
from .descriptor import DescriptorKind, is_local_symbol, parse_scip_symbol
from .index import definition_count, symbol_information_kind_values
from .resolve import (
    DefinedAt, ExternalDstResolver, NodeResolver, defined_at, resolve_dst,
    resolve_node,
)


_ROLE_DEFINITION = 0x01

_EVIDENCE_TYPE = "scip_occurrence_ref"
_CONFIDENCE = 0.85

#: ``SymbolInformation.kind`` values a producer uses for a callable. A
#: reference to one of these is a call site (see the module docstring for
#: the over-claim this accepts and why role bits cannot decide instead).
_CALLABLE_KIND_VALUES: frozenset[int] = frozenset(
    symbol_information_kind_values()[name]
    for name in (
        "Function",
        "Method",
        "StaticMethod",
        "TraitMethod",
        "AbstractMethod",
        "ProtocolMethod",
        "PureVirtualMethod",
        "Constructor",
    )
)


def _declared_kinds(index: Any) -> "dict[str, int]":
    """``symbol -> SymbolInformation.kind`` over EVERY document.

    The kind lives with the DEFINING document's ``SymbolInformation``; a
    cross-file call must read it from there, not from the caller's document.
    A symbol defined outside the index has its record in
    ``Index.external_symbols``, and a kind declared there counts the same
    (:func:`.edges._declared_kinds` reads both too); a document's own record
    wins where both name one symbol.
    """
    kinds: "dict[str, int]" = {}
    for sym_info in index.external_symbols:
        if sym_info.kind:
            kinds[sym_info.symbol] = int(sym_info.kind)
    for doc in index.documents:
        for sym_info in doc.symbols:
            if sym_info.kind:
                kinds[sym_info.symbol] = int(sym_info.kind)
    return kinds


@lru_cache(maxsize=None)
def _descriptor_says_callable(symbol: str) -> bool:
    """Whether the SCIP descriptor grammar itself marks ``symbol`` callable.

    The fallback for a producer that declares NO ``SymbolInformation.kind``
    (scip-python 0.6.6: ``kind == 0`` on every symbol, WI-nanom): a METHOD
    descriptor — ``name().`` — is a function or method in the grammar, so a
    reference to it is a call site. Only consulted when the producer was
    silent; a declared kind keeps winning, because against a producer that
    DOES declare, the leaf suffix alone is wrong (see :mod:`.index`). Cached
    per symbol string:
    an index references the same callee many times.
    """
    try:
        leaf = parse_scip_symbol(symbol).descriptors[-1]
    except (ValueError, IndexError):  # pragma: no cover - a malformed symbol is not callable
        return False
    return leaf.kind is DescriptorKind.METHOD


@lru_cache(maxsize=None)
def _leaf_kind(symbol: str) -> Optional[DescriptorKind]:
    """``symbol``'s leaf descriptor kind, or ``None`` for a malformed symbol."""
    try:
        return parse_scip_symbol(symbol).descriptors[-1].kind
    except (ValueError, IndexError):
        return None


def _is_namespace(symbol: str) -> bool:
    """Whether ``symbol``'s leaf descriptor is a NAMESPACE (``name/``)."""
    return _leaf_kind(symbol) is DescriptorKind.NAMESPACE


def _is_type(symbol: str) -> bool:
    """Whether ``symbol``'s leaf descriptor is a TYPE (``Name#``)."""
    return _leaf_kind(symbol) is DescriptorKind.TYPE


def _edge_type_for(target_symbol: str, declared_kinds: "dict[str, int]") -> str:
    declared = declared_kinds.get(target_symbol)
    if declared is not None:
        return "calls" if declared in _CALLABLE_KIND_VALUES else "references"
    return "calls" if _descriptor_says_callable(target_symbol) else "references"


def _definition_extent(occ: Any) -> Optional[Tuple[int, int, int, int]]:
    """The span a Definition occurrence ENCLOSES, for attribution.

    ``enclosing_range`` when populated and well-formed, else ``range``.
    ``occ`` is a ``scip_pb2.Occurrence``; typed ``Any`` because the
    generated module has no stubs and a precise name would grow the
    mypy strict ratchet (name-defined), as :mod:`.index` also avoids.
    A malformed ``enclosing_range`` (a length other than 3 or 4) is
    treated as absent rather than as fatal, for the same reason a
    malformed ``range`` skips the occurrence: a buggy emitter must not
    abort the pass. See the module docstring for why the distinction
    decides whether this shim attributes to callables at all.
    """
    if len(occ.enclosing_range):
        extent = _parse_range(list(occ.enclosing_range))
        if extent is not None:
            return extent
    return _parse_range(list(occ.range))


def _parse_range(arr: "list[int]") -> Optional[Tuple[int, int, int, int]]:
    """Convert a SCIP ``Occurrence.range`` to (start_line, start_col, end_line, end_col).

    Returns None for unexpected lengths so the caller can skip the
    occurrence rather than aborting the whole document.
    """
    n = len(arr)
    if n == 3:
        return int(arr[0]), int(arr[1]), int(arr[0]), int(arr[2])
    if n == 4:
        return int(arr[0]), int(arr[1]), int(arr[2]), int(arr[3])
    return None


def _contains(outer: Tuple[int, int, int, int], inner: Tuple[int, int, int, int]) -> bool:
    """True if ``outer`` span fully encloses ``inner`` (line/col-wise).

    A point-position (line=start_line, col=start_col) precedes another
    when its line is less, or its line is equal and its col is less
    or equal.
    """
    o_sl, o_sc, o_el, o_ec = outer
    i_sl, i_sc, i_el, i_ec = inner
    starts_ok = (o_sl, o_sc) <= (i_sl, i_sc)
    ends_ok = (o_el, o_ec) >= (i_el, i_ec)
    return starts_ok and ends_ok


def _area(span: Tuple[int, int, int, int]) -> Tuple[int, int]:
    """Lexicographic span size used to rank enclosing definitions.

    Smaller is tighter. We compare line-span first then column-span so
    a 5-line definition always beats a 20-line one regardless of
    column math, which matches how a human reader thinks about nested
    scope.
    """
    sl, sc, el, ec = span
    return (el - sl, ec - sc)


#: One Definition as :func:`type_body_starts` reads it: its symbol, where its
#: name starts (``(line, column)``, 0-indexed) and its extent.
_Placed = Tuple[str, Tuple[int, int], Tuple[int, int, int, int]]


def type_body_starts(defs: "Sequence[_Placed]") -> "Dict[int, Tuple[int, int]]":
    """Where each TYPE Definition's body starts, by its position in ``defs``.

    A type's body starts at its first MEMBER's Definition: one whose symbol
    extends the type's (``T#run().``, ``T#inner.``) and whose name lies inside
    the type's extent. A type parameter (``T#[U]``) is no member: it is in the
    header. Before that point is the type's header (``class A<T> extends B
    implements C``). A type with no member has no entry: all of it is header.
    The one rule both the heritage absorption (:mod:`.edges`) and the
    attribution of a reference (``types_enclose_members``) read.
    """
    starts: "Dict[int, Tuple[int, int]]" = {}
    for at, (owner, _name, extent) in enumerate(defs):
        if not _is_type(owner):
            continue
        members = [
            name for symbol, name, _extent in defs
            if symbol != owner and symbol.startswith(owner)
            and _leaf_kind(symbol) is not DescriptorKind.TYPE_PARAMETER
            and _contains(extent, (name[0], name[1], name[0], name[1]))
        ]
        if members:
            starts[at] = min(members)
    return starts


#: ``site_position(document, line, column)``: a Document position as the
#: emitter wrote it (``line`` 0-indexed, ``column`` in the emitter's unit) ->
#: ``(line, column)`` with the line 1-indexed and the column in UTF-8 bytes,
#: the unit of ``meta["callee_token"]``.
SitePosition = Callable[[str, int, int], Tuple[int, int]]


#: One Definition occurrence of a Document: its extent, its symbol and where
#: its name starts (the record :mod:`.index` places there carries that).
_Definition = Tuple[Tuple[int, int, int, int], str, DefinedAt]


def visible_definition(
    target: str, ref: Tuple[int, int, int, int], defs: "list[_Definition]",
) -> Optional[DefinedAt]:
    """Which of ``target``'s Definitions in this Document a reference at ``ref`` sees.

    Asked only when the Document holds several Definitions of one symbol
    (scip-python's nested ``def fake`` in two methods, WI-pukar). Lexical
    scope decides, as it does in the language: a Definition's SCOPE is the
    innermost other Definition whose extent contains it (the method a
    nested ``def`` sits in), or the whole Document when none does. A
    Definition is visible where its scope contains the reference, and the
    innermost visible scope wins. Two Definitions visible in one scope (a
    method defined twice in one class) are still not told apart: ``None``,
    and the endpoint stays ambiguous -- never "the first" or "the last".
    """
    best: Optional[DefinedAt] = None
    best_area: Optional[Tuple[float, float]] = None
    tied = False
    for index, (extent, symbol, at) in enumerate(defs):
        if symbol != target:
            continue
        scope: Optional[Tuple[int, int, int, int]] = None
        for other, (o_extent, _o_symbol, _o_at) in enumerate(defs):
            if other == index or not _contains(o_extent, extent):
                continue
            if scope is None or _area(o_extent) < _area(scope):
                scope = o_extent
        if scope is not None and not _contains(scope, ref):
            continue
        area: Tuple[float, float] = (
            _area(scope) if scope is not None else (float("inf"), float("inf"))
        )
        if best_area is None or area < best_area:
            best, best_area, tied = at, area, False
        elif area == best_area:
            tied = True
    return None if tied else best


def scip_index_to_call_edges(
    index: scip_pb2.Index,
    *,
    resolve_symbol: NodeResolver,
    run_id: str,
    resolve_external_dst: Optional[ExternalDstResolver] = None,
    site_position: Optional[SitePosition] = None,
    namespaces_enclose: bool = True,
    types_enclose_members: bool = True,
) -> List[Edge]:
    """Emit hypergumbo ``Edge`` objects for SCIP non-Definition Occurrences.

    See the module docstring for enclosure semantics and edge shape;
    ``site_position``, when given, stamps ``meta["callee_token"]`` on the
    ``calls`` edges; ``namespaces_enclose=False`` takes no namespace
    Definition as a caller; ``types_enclose_members=False`` takes no type
    as the caller of a reference in its body.
    """
    out: List[Edge] = []
    declared_kinds = _declared_kinds(index)
    for doc in index.documents:
        # Build the definition list once per document, ordered to make
        # tie-breaking deterministic (equal-area ties go to the first
        # defined symbol).
        defs: "list[_Definition]" = []
        for occ in doc.occurrences:
            if not (occ.symbol_roles & _ROLE_DEFINITION):
                continue
            if is_local_symbol(occ.symbol):
                continue
            if not namespaces_enclose and _is_namespace(occ.symbol):
                continue
            span = _definition_extent(occ)
            if span is None:
                continue
            defs.append((span, occ.symbol, defined_at(occ.range)))
        # Symbols this Document defines more than once: their endpoints
        # say WHICH Definition they name (resolve.py, rule 2; WI-pukar).
        several = {sym for sym, n in definition_count(doc).items() if n > 1}
        body_starts = {} if types_enclose_members else type_body_starts(
            [(sym, (at[0] - 1, at[1]), span) for span, sym, at in defs])

        for occ in doc.occurrences:
            if occ.symbol_roles & _ROLE_DEFINITION:
                continue
            if is_local_symbol(occ.symbol):
                continue
            ref_span = _parse_range(list(occ.range))
            if ref_span is None:
                continue

            enclosing: Optional[str] = None
            enclosing_at: Optional[DefinedAt] = None
            enclosing_area: Optional[Tuple[int, int]] = None
            enclosing_index = -1
            for d_index, (d_span, d_sym, d_at) in enumerate(defs):
                if not _contains(d_span, ref_span):
                    continue
                area = _area(d_span)
                if enclosing_area is None or area < enclosing_area:
                    enclosing = d_sym
                    enclosing_at = d_at
                    enclosing_area = area
                    enclosing_index = d_index

            if enclosing is None or enclosing == occ.symbol:
                continue
            body = body_starts.get(enclosing_index)
            if body is not None and (ref_span[0], ref_span[1]) >= body:
                # In a member the index gives no extent: credited to none.
                continue

            # INV-sipod: both ends are read in this Document. The enclosing
            # Definition is in it by construction; the target may not be.
            # A symbol defined here more than once is named by position: the
            # source by its enclosing Definition, the destination by the
            # Definition the occurrence sees (``visible_definition``).
            src_resolved = resolve_node(
                resolve_symbol, enclosing, doc.relative_path,
                enclosing_at if enclosing in several else None,
            )
            dst_resolved = resolve_dst(
                occ.symbol, doc.relative_path, resolve_symbol, resolve_external_dst,
                visible_definition(occ.symbol, ref_span, defs)
                if occ.symbol in several else None,
            )
            if src_resolved is None or dst_resolved is None:
                continue

            edge_type = _edge_type_for(occ.symbol, declared_kinds)
            meta: "dict[str, Any]" = {
                "scip_src_symbol": enclosing,
                "scip_dst_symbol": occ.symbol,
                "symbol_roles": int(occ.symbol_roles),
            }
            if site_position is not None and edge_type == "calls":
                meta["callee_token"] = list(
                    site_position(doc.relative_path, ref_span[0], ref_span[1]))
            out.append(Edge.create(
                src=src_resolved,
                dst=dst_resolved,
                edge_type=edge_type,
                line=ref_span[0] + 1,
                origin="scip",
                evidence_type=_EVIDENCE_TYPE,
                confidence=_CONFIDENCE,
                meta=meta,
                origin_run_id=run_id,
                # The indexer's own binding chose the target. A target outside
                # the repository loses the mark at finalize.
                resolved_by=(
                    resolved_by.SEMANTIC_BACKEND if edge_type == "calls" else None
                ),
            ))
    return out
