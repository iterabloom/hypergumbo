# SPDX-License-Identifier: AGPL-3.0-or-later
"""The merge pass: two producers' records for one declaration become one Symbol.

ADR-0057 §3, WI-kokiz.

WHY A PASS, AND WHY HERE. When two backends analyse one language — the
tree-sitter ``rust`` incumbent and the ``rust_analyzer`` SCIP arm — each
emits its own Symbol for every declaration it sees, and
``run_all_analyzers`` concatenates both lists, so without this pass every
Phase-C reader would see two records for one function. The merge key is
whole-table (per file, the item whose span contains the other producer's
name token), it rewrites identity that hundreds of ``.src`` / ``.dst`` /
``.kind`` reads key on, and membership must be settled before serialize
(ADR-0043 R1). So it is a declared pass at the top of Phase C, after
relativization and before ``refine_frameworks``, not an on-demand facade.

WHAT IT READS, AND FROM WHERE. Nothing here is Rust-shaped:

* WHO produced a record: ``Symbol.origin_run_id`` joins to an
  ``AnalysisRun`` whose ``pass`` is the producing analyzer's registration
  name. A record whose run is not an anchored producer of its language
  (linkers, synthesis passes, a producer that stayed off) is left alone.
* HOW two producers' records pair: each producer's ``MergeAnchor``
  (:mod:`.registry`, ADR-0057 §10) — ``name_key`` maps ``Symbol.name`` to
  the backend-neutral declaration name, ``span_role`` says whether
  ``Symbol.span`` is the identifier token or the item. Two records pair
  when they share a path and a key and their spans satisfy the roles: a
  token inside an item, an item on the same start and end lines as an
  item, or a token at the same start line and column as a token. The
  incumbent's FILE nodes take no part: a file is not a declaration.
  ``merge_participants``
  supplies the anchored producers and REFUSES, naming the analyzer, a
  producer of a shared language with no declaration; that exception is
  this pass's refusal, and it is not caught here.
* WHICH producer's value the scalar slot keeps: the precedence of the
  ``policy`` argument (:class:`~..arbitration.ArbitrationPolicy`). The
  built-in, ``BUILTIN_POLICY``, is ADR-0057 §5's incumbent-first default
  (:func:`~.registry.incumbent_first`). ``config.toml``'s
  ``[merge] prefer`` / ``[merge.prefer_by_attribute]`` can change it
  (WI-hukuf); commands/survey.py passes ``policy_from_config(...)``. Where the incumbent did not observe an
  attribute and the other producer did (``signature``, ``docstring``,
  ``qualified_name``, ...), the merged record takes the value that exists —
  disjoint coverage is one value with one provenance (§1).

THE MERGED RECORD. A copy of the incumbent's, with: a NEW ``id`` minted from
the merged attributes through ``make_symbol_id`` (ADR-0036: an id derives
from attributes, so the merged attributes give the merged id — which
coincides with the incumbent's exactly when incumbent-first arbitration
leaves every identity attribute the incumbent's); the ITEM span (a SCIP
record spanned over its name token is folded into the item the incumbent
spanned; a leftover is covered below; INV-lodum); ``origin`` = both producers' pass ids,
incumbent first; ``meta`` = the union, the incumbent winning a key both
set, so the SCIP moniker (``scip_symbol``) survives on the merged record;
``origin_run_id`` = this pass's run, since this pass emitted the record as
it now exists, and the two producers are recoverable from ``origin``.

THE ARBITRATION PROPERTY AND THE PROVENANCE SLOT (§1, §4, §6; WI-binis).
Per tracked attribute the members' values form a candidate set — agreement
is one value with two producers, disagreement two values with one each, an
attribute only one producer observed has one entry. The scalar the record
carries is produced by :func:`arbitrate`: a pure function over that set
with ONE stamped default, the policy's precedence for every categorical
attribute — incumbent-first under the built-in, or the
``[merge.prefer_by_attribute]`` order where config sets one (``span`` is the one exception: the item-role
member's span, whichever producer that is — INV-lodum). The choice is
written into the record's ``attribution`` (``field -> [producers holding
the carried value]``) and the losers into ``alternatives`` (``field ->
[{value, origin}]``, present only when contested), the ADR-0057 §6 slot
that ``to_dict`` emits only when set — so a single-producer artifact is
byte-identical. An alternative policy is an opt-in read of the candidate
set, never a second default.

EDGES (§11, §13). ``src``, ``dst`` and ``edge_type`` are identity. Every
edge endpoint (and ``derived_from``) that named a folded record is rewired
to the merged id and its ``edge_key`` reset. Then the participants' edges
that now agree on all three are FOLDED here (not left for
``deduplicate_edges``, whose survivor is encounter order —
``run_all_analyzers`` collects results in registry order (priority, then
name), which is the same every run but is not the policy's precedence,
while the fold must be incumbent-first): the
survivor is the incumbent's edge, the others' call sites are absorbed
(``_absorb_call_site``; an edge that is another producer's account of a call
line a member already stands for is ONE site described twice and is folded
into that member first, ``_absorb_members``: a per-call-site key only one
producer states is that site's value, section 1's "no entry from the producer
that did not observe". Two producers that give one call different lines, as
they can for a call written over several lines, are not paired and stay two
sites), ``origin`` is the union, and ``confidence`` is
COMBINED, not arbitrated by precedence: two DISTINCT inference pathways
(different ``evidence_type``) reaching one edge make it ``corroborated``
at the policy's ``corroborated_confidence`` (default
:data:`CORROBORATED_CONFIDENCE`; ``[merge] corroborated_confidence``) with
both originals kept in
``alternatives``; the same pathway twice is not new evidence and keeps the
incumbent's value. A disagreement on any of the three identity fields
stays two edges, each with its own ``origin`` — that IS the provenance of
the disagreement. One exception (§15, :func:`_absorb_partial_external_keys`)
runs before ``deduplicate_edges``. Two producers' edges with the same ``src``
and ``edge_type``, a shared call line, the same callee under the incumbent's
``name_key``, and exactly one ``dst`` stating the receiver's module are one
call. The partial edge is absorbed into the complete one: ``dst`` is rewritten
from the stated ref, the id is re-minted, and the fold is counted in
:attr:`MergeReport.external_folds`. Usage contexts' ``symbol_ref`` is rewired
the same way.

WHAT IT REFUSES TO GUESS. A record with two candidate partners, or a
candidate claimed by two records, is left unmerged and reported
(:attr:`MergeReport.ambiguous`); a wrong fold would be a false identity
claim. A language
with one producer present is untouched: a tree-sitter-only run is
byte-identical before and after, and no AnalysisRun is appended for a pass
that folded nothing (whether a no-op pass gets a run is a decision ADR-0056
leaves open).

A LEFTOVER'S SPAN (INV-lodum). A token-anchored record the pass did not fold
has no partner item to take, but its producer may have observed the item
too: the SCIP shim carries the Definition's ``enclosing_range`` in
``meta["item_span"]`` when it differs from the token. After pairing — which
runs on the token, so the declared anchor is undisturbed — such a record
takes that span, its id is re-minted from it (ADR-0036) and rewired like a
fold (:attr:`MergeReport.respanned`), whether or not its language had a
second producer. The carrier is dropped from every record, folded or not:
it is the producer's input to this pass, not an attribute. One refusal: an
extent whose re-minted id already names a record keeps the token span, since
taking it would make one id name two records. The record keeps its own
``origin_run_id``: the producer observed both extents, and this pass only
chose between them.
"""
from __future__ import annotations

from dataclasses import MISSING, dataclass, field, fields, replace
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from ..arbitration import (
    BUILTIN_POLICY,
    ArbitrationPolicy,
)
from ..arbitration import CORROBORATED_CONFIDENCE as CORROBORATED_CONFIDENCE  # re-export: the §13 level
from ..axis_meta_keys import call_family_edge_types
from ..pass_clock import PassClock
from ..ir import (
    CONFIDENCE_SOURCE_CORROBORATED,
    PASS_VERSION,
    AnalysisRun,
    Edge,
    NodeId,
    Span,
    Symbol,
    UsageContext,
    _EXTERNAL_MODULE_SENTINEL,
    ExternalRef,
    _absorb_call_site,
    _absorb_same_site,
    _edge_call_lines,
    call_meeting_lines,
    callee_name_of,
    callee_tokens,
    format_legacy_dst,
    mint_edge_id,
    stated_module_of,
    symbol_path_slot,
)
from .base import make_symbol_id
from .registry import (
    SPAN_ROLE_ITEM,
    SPAN_ROLE_TOKEN,
    MergeAnchor,
    RegisteredAnalyzer,
    merge_participants,
)

PASS_ID = "producer-merge"

#: ``CORROBORATED_CONFIDENCE`` (defined in ``arbitration``, re-exported
#: above), ADR-0057 §13: the confidence of an edge two DISTINCT inference
#: pathways reached — ADR-0012's number for a type-resolved call. A declared level,
#: not a formula: ``max`` would launder SCIP's 0.85 emitter constant into
#: evidence and noisy-OR overstates producers reading the same text. The
#: built-in policy's default; configurable as
#: ``[merge] corroborated_confidence`` (WI-hukuf).

#: A file node is not a declaration another producer can hold a record of:
#: its name is its path and its span every line of the file. Under a
#: last-dotted-segment name key its key is the file's EXTENSION, so it would
#: stand as a candidate for any declaration of that name anywhere in the
#: file (a variable ``ts`` in ``a.ts``). It is left out of the pairing table.
_FILE_KIND = "file"

#: Attributes whose candidates are recorded per merged record (ADR-0057 §1).
TRACKED_ATTRIBUTES: Tuple[str, ...] = (
    "name", "kind", "stable_id", "span", "signature", "docstring",
    "qualified_name", "visibility", "modifiers", "is_exported",
)

#: Scalar attributes OUTSIDE the tracked set that the merged record takes from
#: the other producer when the incumbent did not observe them (disjoint
#: coverage, §1, without a provenance entry — they are not in the slot). Every
#: tracked attribute reaches the merged record through :func:`arbitrate`
#: instead, where a sole observer's value is the only candidate.
_FILL_WHEN_INCUMBENT_EMPTY: Tuple[str, ...] = (
    "display_label", "cyclomatic_complexity", "line_span",
)


@dataclass
class MergedRecord:
    """One merged Symbol's provenance, kept for the WI-binis slot."""

    merged_id: str
    language: str
    path: str
    #: producer registration name -> the id of the record it emitted
    members: Dict[str, str]
    #: attribute -> [(value, producers that hold it)]
    candidates: Dict[str, List[Tuple[Any, Tuple[str, ...]]]]


@dataclass
class MergeReport:
    """What the pass did; ``merged`` empty means the pass was a no-op."""

    languages: List[str] = field(default_factory=list)
    merged: List[MergedRecord] = field(default_factory=list)
    #: (record id that could not be folded, candidate partner ids)
    ambiguous: List[Tuple[str, List[str]]] = field(default_factory=list)
    #: every folded id -> the merged id (both members, when they differ)
    id_remap: Dict[str, NodeId] = field(default_factory=dict)
    #: edges removed by the §11 fold (their survivor carries the slot)
    edges_folded: int = 0
    #: folded edges whose two pathways were distinct (§13)
    corroborated: int = 0
    #: partial external identity keys absorbed by a complete one (§15)
    external_folds: int = 0
    #: partial external identity keys completed from a backend's site table (§15.8)
    modules_filled: int = 0
    #: ids of unfolded records that took their producer's item extent (INV-lodum)
    respanned: List[str] = field(default_factory=list)
    run: Optional[AnalysisRun] = None


def _pass_of_run(analysis_runs: Iterable[Mapping[str, Any]]) -> Dict[str, str]:
    return {
        str(run["execution_id"]): str(run["pass"])
        for run in analysis_runs
        if run.get("execution_id") and run.get("pass")
    }


def _anchor(analyzer: RegisteredAnalyzer) -> MergeAnchor:
    # merge_participants returns anchored producers only.
    assert isinstance(analyzer.merge, MergeAnchor)
    return analyzer.merge


def _spans_pair(
    incumbent: Symbol, incumbent_role: str, other: Symbol, other_role: str,
) -> bool:
    a, b = incumbent.span, other.span
    if a is None or b is None:
        return False
    if incumbent_role == SPAN_ROLE_ITEM and other_role == SPAN_ROLE_TOKEN:
        return a.start_line <= b.start_line <= a.end_line
    if incumbent_role == SPAN_ROLE_TOKEN and other_role == SPAN_ROLE_ITEM:
        return b.start_line <= a.start_line <= b.end_line
    if incumbent_role == SPAN_ROLE_ITEM:  # item against item
        return (a.start_line, a.end_line) == (b.start_line, b.end_line)
    return (a.start_line, a.start_col) == (b.start_line, b.start_col)  # token against token


def _value(symbol: Symbol, attribute: str) -> Any:
    got = getattr(symbol, attribute)
    if attribute == "span" and got is not None:
        return (got.start_line, got.end_line, got.start_col, got.end_col)
    return got


def _empty(value: Any) -> bool:
    return value is None or value == "" or value == []


def abstention_blind_attributes(
    record_type: type, attributes: Sequence[str] = TRACKED_ATTRIBUTES,
) -> Tuple[str, ...]:
    """Those ``attributes`` whose default on ``record_type`` is a CONCRETE value.

    Such a field cannot say that nobody looked: an unassigned one is
    indistinguishable from a measured one, so a producer that never computes
    it contributes a phantom candidate on every record it emits (INV-huboz).
    For those attributes — and only those — the producer's
    ``MergeAnchor.observes`` decides instead of the value (ADR-0057 §10).

    Kept as a function over a record type so the derivation itself is
    testable: the live sets are empty (every tracked attribute's default is
    absent, ``is_exported`` included; INV-kubup), and a guard that can only
    be exercised by regressing the tree is not a guard.
    """
    declared = {f.name: f for f in fields(record_type)}
    blind = []
    for attribute in attributes:
        field_ = declared[attribute]
        if field_.default is not MISSING:
            default = field_.default
        elif field_.default_factory is not MISSING:
            default = field_.default_factory()
        else:
            continue  # a required field: every producer supplies it
        if not _empty(default):
            blind.append(attribute)
    return tuple(blind)


#: The live set, DERIVED not listed, so a tracked attribute that gains a
#: concrete default appears here the day it is added and the registry
#: contract test then demands that every anchored producer rule on it. Empty
#: (INV-kubup): every tracked attribute's default is absent, so each
#: record says for itself, per record, whether its producer observed it —
#: which is strictly better information than a per-producer declaration.
ABSTENTION_BLIND_ATTRIBUTES: Tuple[str, ...] = abstention_blind_attributes(Symbol)


def _candidates(
    attribute: str,
    members: Sequence[Tuple[str, Symbol]],
    observed_by: Optional[Mapping[str, frozenset[str]]] = None,
) -> List[Tuple[Any, Tuple[str, ...]]]:
    """(value, producers) per distinct observed value, incumbent's value first.

    ``observed_by`` maps a producer to the :data:`ABSTENTION_BLIND_ATTRIBUTES`
    it declared it computes. For every other attribute the VALUE says whether
    it was observed, per record, and the declaration is not consulted. Omit it
    (edge folding does) and no blind attribute contributes at all — the safe
    direction, since a phantom candidate is asserted evidence.
    """
    out: List[Tuple[Any, List[str]]] = []
    for producer, symbol in members:
        if attribute in ABSTENTION_BLIND_ATTRIBUTES and attribute not in (
            (observed_by or {}).get(producer) or frozenset()
        ):
            continue  # this producer did not declare that it observes it (§1, §10)
        value = _value(symbol, attribute)
        if _empty(value):
            continue  # not observed by this producer: no entry (§1)
        for existing in out:
            if existing[0] == value:
                existing[1].append(producer)
                break
        else:
            out.append((value, [producer]))
    return [(value, tuple(producers)) for value, producers in out]


Candidate = Tuple[Any, Tuple[str, ...]]


def arbitrate(candidates: Sequence[Candidate], precedence: Sequence[str]) -> Candidate:
    """The ADR-0057 §4 arbitration property for a categorical attribute.

    Pure over the candidate set: the value held by the earliest producer in
    ``precedence`` wins; ties cannot arise because a producer holds one
    value. The built-in policy's ``precedence`` is incumbent first (§5);
    ``config.toml`` can set another order (WI-hukuf), and a caller with
    another policy passes another order and reads the same candidates.
    """
    rank = {producer: index for index, producer in enumerate(precedence)}
    return min(candidates, key=lambda c: min(rank.get(p, len(rank)) for p in c[1]))


def _serializable(attribute: str, value: Any) -> Any:
    if attribute == "span":
        start_line, end_line, start_col, end_col = value
        return {"start_line": start_line, "end_line": end_line,
                "start_col": start_col, "end_col": end_col}
    return value


def _stamp_slot(
    record: Any,
    members: Sequence[Tuple[str, Any]],
    attributes: Sequence[str],
    precedence: Sequence[str],
    *,
    chosen: Optional[Dict[str, Candidate]] = None,
    precedence_by_attribute: Optional[Mapping[str, Sequence[str]]] = None,
    observed_by: Optional[Mapping[str, frozenset[str]]] = None,
) -> Dict[str, Candidate]:
    """Arbitrate every attribute, set the scalar, write attribution / alternatives.

    ``chosen`` pre-decides attributes whose rule is not precedence (the item
    span; a corroborated confidence). ``precedence_by_attribute`` is the
    policy's per-attribute order where one is declared (WI-hukuf); every
    other attribute uses ``precedence``. Returns the winners so a caller can
    apply a value that is not a plain setattr (a ``Span`` object).
    """
    attribution: Dict[str, List[str]] = {}
    alternatives: Dict[str, List[Dict[str, Any]]] = {}
    winners: Dict[str, Candidate] = {}
    for attribute in attributes:
        candidates = _candidates(attribute, members, observed_by)
        if not candidates:
            continue  # nobody observed it: no entry at all (§1)
        order = (precedence_by_attribute or {}).get(attribute, precedence)
        winner = (chosen or {}).get(attribute) or arbitrate(candidates, order)
        winners[attribute] = winner
        attribution[attribute] = list(winner[1])
        losers = [c for c in candidates if c[0] != winner[0]]
        if losers:
            alternatives[attribute] = [
                {"value": _serializable(attribute, value), "origin": list(producers)}
                for value, producers in losers
            ]
        if attribute != "span":
            setattr(record, attribute, winner[0])
    record.attribution = attribution or None
    record.alternatives = alternatives or None
    return winners


def _merge_one(
    incumbent_name: str,
    incumbent: Symbol,
    incumbent_role: str,
    other_name: str,
    other: Symbol,
    other_role: str,
    run_id: str,
    *,
    precedence_by_attribute: Optional[Mapping[str, Sequence[str]]] = None,
    observed_by: Optional[Mapping[str, frozenset[str]]] = None,
) -> Tuple[Symbol, MergedRecord]:
    merged = replace(incumbent)
    members = [(incumbent_name, incumbent), (other_name, other)]
    precedence = [incumbent_name, other_name]
    # The ITEM span: whichever member spans the item (INV-lodum) — the
    # one attribute not decided by precedence. (A member with no span never
    # pairs — _spans_pair — so both spans exist here.)
    item_holder = other if (incumbent_role != SPAN_ROLE_ITEM and other_role == SPAN_ROLE_ITEM) else incumbent
    item_span = _value(item_holder, "span")
    span_candidates = _candidates("span", members)
    chosen_span = next(c for c in span_candidates if c[0] == item_span)
    _stamp_slot(merged, members, TRACKED_ATTRIBUTES, precedence, chosen={"span": chosen_span},
                precedence_by_attribute=precedence_by_attribute, observed_by=observed_by)
    if item_holder.span is not None:
        merged.span = replace(item_holder.span)
    for attribute in _FILL_WHEN_INCUMBENT_EMPTY:
        if _empty(getattr(merged, attribute)) and not _empty(getattr(other, attribute)):
            setattr(merged, attribute, getattr(other, attribute))
    # meta: union, incumbent wins a key both set.
    meta: Dict[str, Any] = dict(other.meta or {})
    meta.update(incumbent.meta or {})
    meta.pop("item_span", None)  # the producer's input, spent: the record has the item span
    merged.meta = meta or None
    # origin: both producers, incumbent first (INV-jidat: pass ids that contributed).
    origins = list(incumbent.origin if isinstance(incumbent.origin, list) else [incumbent.origin])
    for origin in (other.origin if isinstance(other.origin, list) else [other.origin]):
        if origin and origin not in origins:
            origins.append(origin)
    merged.origin = origins
    merged.origin_run_id = run_id
    span = merged.span
    language = merged.language or ""
    merged.id = make_symbol_id(
        language, merged.path,
        span.start_line if span else 0, span.end_line if span else 0,
        merged.name, merged.kind,
    )
    record = MergedRecord(
        merged_id=merged.id,
        language=language,
        path=merged.path,
        members={incumbent_name: incumbent.id, other_name: other.id},
        candidates={attr: _candidates(attr, members, observed_by) for attr in TRACKED_ATTRIBUTES},
    )
    return merged, record


def _take_item_extents(symbols: List[Symbol], report: MergeReport) -> None:
    """Span every unfolded record carrying ``meta["item_span"]`` over it.

    See "A LEFTOVER'S SPAN" in the module docstring. Replaces each such
    record in ``symbols`` with a copy whose span and id are the item's and
    records the id change in ``report.id_remap`` for the caller's rewiring;
    a record whose re-minted id is already taken keeps its span and loses
    only the carrier.
    """
    taken = {s.id for s in symbols}
    for index, symbol in enumerate(symbols):
        if not symbol.meta or "item_span" not in symbol.meta:
            continue
        kept: Dict[str, Any] = dict(symbol.meta or {})
        extent = kept.pop("item_span")
        symbol.meta = kept or None  # the carrier is spent, whichever span the record keeps
        span = Span(start_line=extent["start_line"], end_line=extent["end_line"],
                    start_col=extent["start_col"], end_col=extent["end_col"])
        new_id = make_symbol_id(symbol.language or "", symbol.path,
                                span.start_line, span.end_line, symbol.name, symbol.kind)
        if new_id in taken:
            continue
        symbols[index] = replace(symbol, id=new_id, span=span)
        taken.add(new_id)
        report.id_remap[symbol.id] = new_id
        report.respanned.append(new_id)


def _fold_edges(
    edges: List[Edge],
    pass_of_run: Mapping[str, str],
    precedence: Sequence[str],
    run_id: str,
    report: MergeReport,
    *,
    policy: ArbitrationPolicy = BUILTIN_POLICY,
    precedence_by_attribute: Optional[Mapping[str, Sequence[str]]] = None,
) -> None:
    """§11 / §13: fold the participants' edges that agree on (src, dst, edge_type)."""
    rank = {producer: index for index, producer in enumerate(precedence)}
    groups: Dict[Tuple[str, str, str], List[Tuple[str, Edge]]] = {}
    for edge in edges:
        producer = pass_of_run.get(edge.origin_run_id)
        if producer is None or producer not in rank:
            continue
        groups.setdefault((edge.src, edge.dst, edge.edge_type), []).append((producer, edge))
    dropped: set[int] = set()
    for group in groups.values():
        if len({producer for producer, _ in group}) < 2:
            continue
        group.sort(key=lambda item: rank[item[0]])
        survivor_name, survivor = group[0]
        others = group[1:]
        members = list(group)
        # A producer may hold several edges on one key (SCIP emits one per
        # occurrence): provenance names each producer once, in precedence order.
        producers = list(dict.fromkeys(producer for producer, _ in group))
        originals = list(dict.fromkeys((producer, edge.confidence) for producer, edge in group))
        distinct_pathways = len({edge.evidence_type for _, edge in group}) > 1
        chosen: Dict[str, Candidate] = {}
        if distinct_pathways:
            chosen["confidence"] = (policy.corroborated_confidence, tuple(producers))
            survivor.confidence_source = CONFIDENCE_SOURCE_CORROBORATED
            report.corroborated += 1
        winners = _stamp_slot(
            survivor, members, ("confidence", "evidence_type"), precedence, chosen=chosen,
            precedence_by_attribute=precedence_by_attribute,
        )
        if distinct_pathways:
            # Every original is an alternative to the combined value (§13).
            assert survivor.alternatives is not None
            survivor.alternatives["confidence"] = [
                {"value": confidence, "origin": [producer]} for producer, confidence in originals
            ]
        del winners
        _absorb_members(survivor, group)
        dropped.update(id(other) for _producer_name, other in others)
        survivor.origin_run_id = run_id
        survivor.edge_key = None
        report.edges_folded += len(others)
    if dropped:
        edges[:] = [edge for edge in edges if id(edge) not in dropped]


def _pairing_lines(edge: Edge) -> List[int]:
    """The lines two producers' accounts of *edge*'s call sites are paired on.

    An edge that is one call site and states where its callee's name is
    (``meta["callee_token"]``) is paired on the name's line: its own line is
    where the call expression starts, which for a call low in a chain written
    over several lines is not where a type backend's edge for it is
    (:func:`~hypergumbo_core.ir.call_meeting_lines`). Every other edge is
    paired on its call lines.
    """
    lines = _edge_call_lines(edge)
    if len(lines) != 1:
        return lines
    return [call_meeting_lines(edge)[lines[0]][-1]]


def _second_accounts(members: Sequence[Tuple[str, Edge]]) -> Dict[int, Edge]:
    """``id(edge) -> the edge whose call site it describes a second time``.

    ``members`` are in precedence order. Two producers' edges are one call
    site when each stands for exactly one line, the lines they are paired on
    are equal (:func:`_pairing_lines`), and on
    that line each of the producers holds exactly ONE member: with two calls
    of one producer on a line, nothing says which of them the other
    producer's edge describes, so every edge there stays a site of its own.
    The first member on a paired line is the one the others describe.
    """
    by_line: Dict[int, Dict[str, List[Edge]]] = {}
    for producer, edge in members:
        lines = _pairing_lines(edge)
        if len(lines) == 1:
            by_line.setdefault(lines[0], {}).setdefault(producer, []).append(edge)
    described: Dict[int, Edge] = {}
    for per_producer in by_line.values():
        if len(per_producer) < 2 or any(len(held) != 1 for held in per_producer.values()):
            continue
        first, *rest = (held[0] for held in per_producer.values())
        for other in rest:
            described[id(other)] = first
    return described


def _absorb_members(survivor: Edge, members: Sequence[Tuple[str, Edge]]) -> None:
    """Absorb every member but ``survivor`` (the first, in precedence order).

    ONE CALL SITE DESCRIBED TWICE IS NOT TWO SITES. The members that are a
    second producer's account of a call line another member already stands
    for (:func:`_second_accounts`) are folded into that member first
    (``_absorb_same_site``): a per-call-site key only one producer states is
    that site's value (ADR-0057 section 1). The sites are then unioned into
    the survivor as before (``_absorb_call_site``), where a site that omits
    a key does disagree with one that states it. ``origin`` is the union.
    """
    described = _second_accounts(members)
    origins = list(survivor.origin)
    for _producer, other in members[1:]:
        for origin in other.origin:
            if origin not in origins:
                origins.append(origin)
    for _producer, other in members[1:]:
        first = described.get(id(other))
        if first is not None:
            _absorb_same_site(first, other)
    for _producer, other in members[1:]:
        if id(other) not in described:
            _absorb_call_site(survivor, other)
    survivor.origin = origins


#: An external target's legacy ``dst`` ends in this kind slot before
#: ``apply_external_id_remap`` rewrites it to ``external_symbol`` in finalize.
#: The merge pass runs long before that, so this is what "outside the repo"
#: looks like here.
_EXTERNAL_KIND_SUFFIX = ":unresolved"


def _external_language(edge: Edge) -> Optional[str]:
    """The language slot of an edge pointing outside the repo, else ``None``."""
    if not edge.dst.endswith(_EXTERNAL_KIND_SUFFIX):
        return None
    language = edge.dst.split(":", 1)[0]
    return language or None


def _absorb_partial_external_keys(
    edges: List[Edge],
    pass_of_run: Mapping[str, str],
    precedence: Sequence[str],
    run_id: str,
    report: MergeReport,
    name_key_by_language: Mapping[str, Any],
    *,
    policy: ArbitrationPolicy = BUILTIN_POLICY,
    precedence_by_attribute: Optional[Mapping[str, Sequence[str]]] = None,
) -> None:
    """§15: a partial external identity key is absorbed by a complete one.

    Runs on what §11's fold left over. The two edges are the same call seen
    by two producers, one of which determined the receiver's module and one
    of which did not, so their ``dst`` strings differ and §11 kept both. The
    key is §14's — same ``src``, a shared call line, the same ``edge_type``,
    the same callee under the INCUMBENT's declared ``name_key`` — plus
    "exactly one side states a module".

    Placement is load-bearing and is why this lives in the merge pass rather
    than in finalize: ``deduplicate_edges`` has not run, so every edge here
    is still one call site. After it, a stub carries ``meta["call_lines"]``
    for N sites and absorbing it would assert the twin's module of all N.
    """
    rank = {producer: index for index, producer in enumerate(precedence)}
    sites: Dict[Tuple[str, int, str, str], List[Tuple[str, Edge]]] = {}
    for edge in edges:
        producer = pass_of_run.get(edge.origin_run_id)
        if producer is None or producer not in rank:
            continue
        language = _external_language(edge)
        if language is None:
            continue
        name_key = name_key_by_language.get(language)
        if name_key is None:
            continue
        ref = edge.dst_ref
        name = callee_name_of(
            edge.dst, meta=edge.meta, dst_ref_name=ref.name if ref is not None else None
        )
        if not name:
            continue  # no name information: nothing to pair on (INV-difud)
        keyed = name_key(name)
        for line in _pairing_lines(edge):
            sites.setdefault((edge.src, line, edge.edge_type, keyed), []).append((producer, edge))

    dropped: set[int] = set()
    for site in sorted(sites):
        group = [(p, e) for p, e in sites[site] if id(e) not in dropped]
        partials = [(p, e) for p, e in group if e.dst_ref is None]
        completes = [(p, e) for p, e in group if stated_module_of(e) is not None]
        if not partials or not completes:
            continue
        modules = {stated_module_of(e).module_path for _, e in completes}  # type: ignore[union-attr]
        if len(modules) > 1 or len(partials) > 1:
            # §15.5: more than one complete candidate that disagree, or one
            # complete claimed by two partials. Refused and reported, never
            # guessed — a wrong fold would be a false identity.
            report.ambiguous.append((partials[0][1].id, [e.id for _, e in completes]))
            continue
        partial_producer = partials[0][0]
        stating = sorted(
            (item for item in completes if item[0] != partial_producer),
            key=lambda item: rank[item[0]],
        )
        if not stating:
            continue  # one producer's two calls on a line are not a contradiction
        stating_producer, stated = stating[0][0], stated_module_of(stating[0][1])
        assert stated is not None  # `stating` is drawn from `completes`

        members = sorted(group, key=lambda item: rank[item[0]])
        survivor_name, survivor = members[0]
        del survivor_name
        others = members[1:]
        producers = list(dict.fromkeys(producer for producer, _ in members))
        originals = list(dict.fromkeys((p, e.confidence) for p, e in members))
        distinct_pathways = len({edge.evidence_type for _, edge in members}) > 1
        chosen: Dict[str, Candidate] = {}
        if distinct_pathways:
            chosen["confidence"] = (policy.corroborated_confidence, tuple(producers))
            survivor.confidence_source = CONFIDENCE_SOURCE_CORROBORATED
            report.corroborated += 1
        _stamp_slot(
            survivor, members, ("confidence", "evidence_type"), precedence, chosen=chosen,
            precedence_by_attribute=precedence_by_attribute,
        )
        if distinct_pathways:
            assert survivor.alternatives is not None
            survivor.alternatives["confidence"] = [
                {"value": confidence, "origin": [producer]} for producer, confidence in originals
            ]
        _absorb_members(survivor, members)
        dropped.update(id(other) for _name, other in others)
        survivor.origin_run_id = run_id
        # §15.2: the survivor takes the STATED ref and a dst rebuilt from it,
        # so the id it derives from has changed and must be re-minted.
        survivor.dst_ref = stated
        survivor.dst = format_legacy_dst(stated)
        survivor.id = mint_edge_id(survivor.src, survivor.dst, survivor.edge_type, survivor.line)
        survivor.edge_key = None
        # §15.6: the loser is an ABSTENTION, and §1 says an abstention
        # contributes no entry at all — so the stating producer is named in
        # `attribution` and `alternatives` gains nothing. Recording
        # `module_path: "external"` here would stamp the defect into the slot
        # that exists to cure it.
        survivor.attribution = {**(survivor.attribution or {}), "dst_ref": [stating_producer]}
        report.edges_folded += len(others)
        report.external_folds += 1
    if dropped:
        edges[:] = [edge for edge in edges if id(edge) not in dropped]


def _named_at_every_site(
    tokens: Sequence[Tuple[int, int]], sites: Mapping[Tuple[int, int], Sequence[Any]],
) -> Optional[Any]:
    """The one library member a backend's index names at EVERY token of
    ``tokens``, or ``None``: a token with no occurrence, one whose
    occurrences are not all that same library member (an in-repository
    record, a local, a symbol the backend gave no name), or two tokens
    that name different members."""
    named: Optional[Any] = None
    for token in tokens:
        entries = sites.get(token)
        if not entries:
            return None
        first = entries[0]
        # A LibraryTarget, read by its fields: its module needs the protobuf
        # runtime, which this pass must import without.
        if getattr(first, "module", None) is None or any(entry != first for entry in entries):
            return None
        if named is not None and first != named:
            return None
        named = first
    return named


def _fill_modules_from_sites(
    edges: List[Edge],
    symbols: Sequence[Symbol],
    site_references: Mapping[str, Mapping[Tuple[int, int], Sequence[Any]]],
    pass_of_run: Mapping[str, str],
    precedence: Sequence[str],
    report: MergeReport,
    name_key_by_language: Mapping[str, Any],
) -> None:
    """§15.8: a partial external key is completed by what a backend's index
    names at the call's callee token.

    §15.2 folds two EDGES at one ``src`` and line. A backend's index gives
    no declaration to an anonymous callback, an object-literal method or
    top-level code, so for a call written there it has no edge at that
    ``src`` (or none at all) and the syntax arm's stub stays partial. Both
    producers do state where the callee's name is written, and the
    backend's site table says what its index references at that token. A
    call-family edge of an anchored producer that abstains on its module
    (``dst_ref is None`` and the ``external`` sentinel in its ``dst``; an
    edge whose ``dst`` names a module is left as written), and that states
    the token of every call site it stands for, takes the module the table
    names when every occurrence at every one of those tokens is one and the
    same library member, stated by ANOTHER anchored producer of the
    language, whose name is the stub's under the incumbent's ``name_key``.
    The edge stays its producer's (``origin``, ``origin_run_id``); ``dst``
    is rebuilt from the completed key, the id is re-minted, and
    ``attribution["dst_ref"]`` names the producer that stated the module
    (§15.6). The completed key's name is the member's: a producer that
    wrote the owner into the name for want of a module (Rust's
    ``String::with_capacity``) has it in the module now, and its
    ``callee_name`` follows, so the edge reads as that producer's own
    module-named calls do (``std::fs::File`` and ``create``). Nothing is
    chosen: where the table does not name one member, the edge is left
    partial.
    """
    path_of = {symbol.id: symbol.path for symbol in symbols}
    anchored = set(precedence)
    family = call_family_edge_types()
    for edge in edges:
        if edge.is_resolved or edge.dst_ref is not None or edge.edge_type not in family:
            continue
        producer = pass_of_run.get(edge.origin_run_id)
        language = _external_language(edge)
        name_key = name_key_by_language.get(language) if language is not None else None
        if producer not in anchored or name_key is None or language is None:
            continue
        if symbol_path_slot(edge.dst) != _EXTERNAL_MODULE_SENTINEL:
            continue
        sites = site_references.get(path_of.get(edge.src, ""))
        tokens = callee_tokens(edge)
        if sites is None or not tokens:
            continue
        library = _named_at_every_site(tokens, sites)
        if library is None:
            continue
        stating = pass_of_run.get(library.run_id)
        name = callee_name_of(edge.dst, meta=edge.meta, dst_ref_name=None)
        if (stating not in anchored or stating == producer or not name
                or name_key(library.name) != name_key(name)):
            continue
        stated = ExternalRef(lang=language, module_path=library.module, name=library.name)
        if name != library.name and (edge.meta or {}).get("callee_name") == name:
            edge.meta = {**(edge.meta or {}), "callee_name": library.name}
        edge.dst_ref = stated
        edge.dst = format_legacy_dst(stated)
        edge.id = mint_edge_id(edge.src, edge.dst, edge.edge_type, edge.line)
        edge.edge_key = None
        edge.attribution = {**(edge.attribution or {}), "dst_ref": [stating]}
        if (edge.meta or {}).get(AWAITS_BACKEND):
            edge.meta = {k: v for k, v in (edge.meta or {}).items() if k != AWAITS_BACKEND}
        report.modules_filled += 1


#: The fact of a stub its producer wrote only for a backend to name
#: (``make_unresolved_edge(awaits_backend=True)``).
AWAITS_BACKEND = "awaits_backend"


def drop_stubs_no_backend_named(edges: List[Edge]) -> int:
    """Remove, in place, every stub still waiting for a backend; how many.

    A syntax analyzer withholds a call it can say nothing about: a generic
    name (Rust's ``flush``, ``map``, ``unwrap``) on a receiver of no known
    type. A type backend knows the receiver, and its answer reaches the map
    by completing a stub (:func:`_fill_modules_from_sites`), so the analyzer
    writes such a call as a stub that carries ``awaits_backend``. The merge
    takes the fact off each stub it names. What still carries it here was
    named by nobody: with no backend that is all of them, and the map is
    what it was before such stubs were written. Called once, right after
    :func:`merge_producer_records`, before any linker or consumer reads an
    edge.
    """
    before = len(edges)
    edges[:] = [edge for edge in edges if not (edge.meta or {}).get(AWAITS_BACKEND)]
    return before - len(edges)


def merge_producer_records(
    symbols: List[Symbol],
    edges: List[Edge],
    analysis_runs: List[Dict[str, Any]],
    *,
    usage_contexts: Optional[List[UsageContext]] = None,
    policy: ArbitrationPolicy = BUILTIN_POLICY,
    site_references: Optional[Mapping[str, Mapping[Tuple[int, int], Sequence[Any]]]] = None,
) -> MergeReport:
    """Fold two anchored producers' records for one declaration into one.

    ``site_references`` is the backends' site table
    (:mod:`hypergumbo_core.scip.sites`): with it, a call a producer left
    without a module takes the one the table names at its callee token
    (:func:`_fill_modules_from_sites`).

    ``policy`` (WI-hukuf) decides precedence among a language's producers —
    the built-in is incumbent first — and the §13 corroboration level.

    Mutates ``symbols`` (folded records replaced in place by the merged one,
    the other member dropped), ``edges`` and ``usage_contexts`` (endpoints
    rewired), and ``analysis_runs`` (this pass's run appended when it merged
    anything). Returns the :class:`MergeReport`.

    Raises:
        UndeclaredProducerError: a producer of a shared language has no merge
            declaration (from :func:`~.registry.merge_participants`). This is
            the refusal ADR-0057 §10 requires; it is not caught here.
    """
    clock = PassClock()  # WI-nuvam: wall + own-thread CPU of this serial pass
    report = MergeReport()
    pass_of_run = _pass_of_run(analysis_runs)

    # language -> producer -> its records
    by_language: Dict[str, Dict[str, List[Symbol]]] = {}
    for symbol in symbols:
        producer = pass_of_run.get(symbol.origin_run_id)
        if producer is None or symbol.language is None:
            continue  # not a producer's record, or nothing to key a language on
        by_language.setdefault(symbol.language, {}).setdefault(producer, []).append(symbol)

    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)  # nosec B106 — a pass id, not a password
    replacement: Dict[int, Symbol] = {}  # id(incumbent record) -> merged record
    dropped: set[int] = set()
    precedence: List[str] = []  # every merged language's producers, in policy order
    by_attribute: Dict[str, List[str]] = {}  # the policy's per-attribute orders, across languages
    name_key_of: Dict[str, Any] = {}  # language -> the incumbent's declared name key (§10, §15)

    for language in sorted(by_language):
        present = by_language[language]
        if len(present) < 2:
            continue
        participants = [a for a in merge_participants(language) if a.name in present]
        if len(participants) < 2:
            continue
        ordered = policy.order(participants)
        # What each producer DECLARED it observes among the attributes whose
        # value cannot say so (§10). An anchored producer that has not ruled
        # observes none of them — the registry contract test is what stops a
        # shipped producer from silently landing there.
        observed_by = {
            a.name: frozenset(_anchor(a).observes or ()) for a in ordered
        }
        incumbent_analyzer, alternatives = ordered[0], ordered[1:]
        incumbent_anchor = _anchor(incumbent_analyzer)
        report.languages.append(language)
        precedence.extend(a.name for a in ordered if a.name not in precedence)
        name_key_of[language] = incumbent_anchor.name_key
        language_by_attribute = policy.precedence_by_attribute(participants)
        for attribute, names in language_by_attribute.items():
            known = by_attribute.setdefault(attribute, [])
            known.extend(n for n in names if n not in known)

        index: Dict[Tuple[str, str], List[Symbol]] = {}
        for record in present[incumbent_analyzer.name]:
            if record.kind == _FILE_KIND:
                continue
            index.setdefault((record.path, incumbent_anchor.name_key(record.name)), []).append(record)

        for alternative in alternatives:
            anchor = _anchor(alternative)
            claims: Dict[int, List[Symbol]] = {}  # id(incumbent record) -> claimants
            partner_of: Dict[int, List[Symbol]] = {}  # id(alt record) -> candidates
            for record in present[alternative.name]:
                key = (record.path, anchor.name_key(record.name))
                candidates = [
                    inc for inc in index.get(key, [])
                    if _spans_pair(inc, incumbent_anchor.span_role, record, anchor.span_role)
                ]
                partner_of[id(record)] = candidates
                for inc in candidates:
                    claims.setdefault(id(inc), []).append(record)
            for record in present[alternative.name]:
                candidates = partner_of[id(record)]
                if not candidates:
                    continue  # this producer alone saw it: stays as emitted
                if len(candidates) > 1 or len(claims[id(candidates[0])]) > 1:
                    report.ambiguous.append((record.id, [c.id for c in candidates]))
                    continue
                incumbent_record = candidates[0]
                survivor = replacement.get(id(incumbent_record), incumbent_record)
                merged, merged_record = _merge_one(
                    incumbent_analyzer.name, survivor, incumbent_anchor.span_role,
                    alternative.name, record, anchor.span_role, run.execution_id,
                    precedence_by_attribute=language_by_attribute,
                    observed_by=observed_by,
                )
                if id(incumbent_record) in replacement:
                    # A third producer joining an already-merged record.
                    earlier = next(m for m in report.merged if m.merged_id == survivor.id)
                    earlier.members.update(merged_record.members)
                    earlier.merged_id = merged.id
                    earlier.candidates = merged_record.candidates
                else:
                    report.merged.append(merged_record)
                replacement[id(incumbent_record)] = merged
                dropped.add(id(record))
                for original in (incumbent_record.id, survivor.id, record.id):
                    if original != merged.id:
                        report.id_remap[original] = merged.id

    if report.merged:
        symbols[:] = [
            replacement.get(id(s), s) for s in symbols if id(s) not in dropped
        ]
    _take_item_extents(symbols, report)
    remap = report.id_remap
    for edge in edges:
        changed = False
        if edge.src in remap:
            edge.src = remap[edge.src]
            changed = True
        if edge.dst in remap:
            edge.dst = remap[edge.dst]
            changed = True
        if edge.derived_from and any(x in remap for x in edge.derived_from):
            edge.derived_from = [remap.get(x, x) for x in edge.derived_from]
        if changed:
            edge.edge_key = None  # the caller's deduplicate_edges recomputes it
    for context in usage_contexts or []:
        if context.symbol_ref in remap:
            context.symbol_ref = remap[context.symbol_ref]
    if precedence:
        _fold_edges(edges, pass_of_run, precedence, run.execution_id, report,
                    policy=policy, precedence_by_attribute=by_attribute)
        _absorb_partial_external_keys(
            edges, pass_of_run, precedence, run.execution_id, report, name_key_of,
            policy=policy, precedence_by_attribute=by_attribute,
        )
        if site_references:
            _fill_modules_from_sites(
                edges, symbols, site_references, pass_of_run, precedence, report, name_key_of)
    if not report.merged and not report.edges_folded:
        return report

    run.nodes_emitted = len(report.merged)
    clock.read().stamp(run)
    report.run = run
    analysis_runs.append(run.to_dict())
    return report
