# SPDX-License-Identifier: AGPL-3.0-or-later
"""Canonical registry of ``Symbol.meta`` and ``Edge.meta`` key names.

Following the four-part axis-declaration template in
[ADR-0024](../../../../docs/adr/0024-axis-declaration-template.md)
(WI-runod), a *meta key* is declared once here with its axis (``symbol_meta``,
``edge_meta``, or ``entrypoint_meta``) and a short description of what the
key encodes. Which writes are CHECKED against this registry, and which are
not yet, is stated under "Coverage scope" below.

This module is the structural sibling of
:mod:`hypergumbo_core.symbol_kinds` and
:mod:`hypergumbo_core.evidence_types`. Same shape, different field:
``Symbol.kind`` and ``Edge.evidence_type`` are *enum-valued scalars*
on their parent dataclasses; ``Symbol.meta`` and ``Edge.meta`` are
*open dict fields* whose key names are the vocabulary being tracked.

Axis taxonomy
-------------

- ``symbol_meta`` — the key appears on ``Symbol.meta``. Example:
  ``framework_role`` (the home of framework-role values folded out of
  ``Symbol.kind``; audit-findings 0013).
- ``edge_meta`` — the key appears on ``Edge.meta``. Example:
  ``framework_dispatch`` (the home of framework-specific values folded
  out of ``Edge.evidence_type``; audit-findings 0014).
- ``entrypoint_meta`` — the key appears on ``Entrypoint.meta``
  (``entrypoints.Entrypoint``, not an ``ir.py`` dataclass). Example:
  ``evidence_type`` (the Entrypoint analog of the
  ``Edge.evidence_type`` inference-pathway axis, nested under ``meta``
  rather than added as a typed field on ``Entrypoint``; WI-rukam). The value
  vocabularies live as single-source frozensets in ``entrypoints.py``
  (``ENTRYPOINT_SOURCES`` / ``ENTRYPOINT_EVIDENCE_TYPES``).

The registry declares each key on exactly one axis: names are unique, so
a key written on both dicts has one entry. Several linker keys are
written on both and registered on ``edge_meta`` only (``topic``,
``event_name``, ``operation_type``, ``query_type``); passing them to a
``Symbol`` constructor is not checked (see "Coverage scope").

Why a registry rather than free-form strings
--------------------------------------------

Three structural problems the registry solves, mirroring the
``symbol_kinds`` / ``evidence_types`` rationale:

1. **Producer / consumer coherence.** When producer A writes
   ``edge.meta["framewok_role"] = ...`` (typo) and consumer B reads
   ``meta.get("framework_role")``, the consumer silently gets
   ``None``. A registry plus an AST-walking drift linter catches this
   shape at commit time.
2. **Fold-residue discoverability.** The values folded out of
   ``Symbol.kind`` and ``Edge.evidence_type`` live in meta keys.
   Without a registry, a consumer trying to "list every framework
   role we recognise" has no canonical place to look: the answer is
   scattered across the linker and analyzer files.
3. **Promotion gating per
   [ADR-0024 §"Fold-residue discipline"](../../../../docs/adr/0024-axis-declaration-template.md#fold-residue-discipline).**
   When a meta key recurs (≥3 distinct values OR ≥2 producer
   modules), the rule is to consider promoting it to a sibling typed
   field on the parent dataclass. The registry is what lets us
   notice when the threshold is met.

Per-key declarations beyond the axis
------------------------------------

Each ``MetaKeySpec`` also carries three optional contracts:

- **Write discipline (INV-hazov).** ``write_discipline`` declares how many
  writers may reach the key: ``single_writer``, ``merge_union``,
  ``producer_primary``, ``refines``, or the default ``unaudited``
  (``WRITE_DISCIPLINES``). :func:`write_meta_key` applies it — it raises on a
  conflicting second ``single_writer`` value, unions ``merge_union`` values,
  and keeps the first ``producer_primary`` value — and
  :func:`filter_meta_key` is the one sanctioned way to narrow a
  ``merge_union`` key. ``merge_union``, ``producer_primary`` and ``refines``
  owe a ``discipline_note`` (``DISCIPLINES_REQUIRING_A_NOTE``).
- **Per-call-site keys (INV-vukiv).** ``per_call_site=True`` marks a key whose
  value varies by call site. When ``ir.deduplicate_edges``,
  ``ir.apply_external_id_remap`` or the merge pass
  (``analyze/merge_producers.py``) collapses sites that disagree (all three
  route through ``ir._absorb_call_site``), or the merge pass folds two
  producers' disagreeing accounts of one site (``ir._absorb_same_site``), the
  singular key is dropped and a derived ``<key>_values`` companion holds the
  distinct values; those
  companions are generated into ``META_KEYS`` by
  ``_per_call_site_values_specs`` rather than hand-listed (see
  :func:`per_call_site_keys`).
- **Edge-type applicability (ADR-0038 ruling 2).** ``applicable_edge_types``
  / ``na_edge_types`` say where a ``None`` value means missing data versus
  "does not arise". ``access_mode`` carries the complete matrix
  (:func:`access_mode_applicable_edge_types`,
  :func:`access_mode_na_edge_types`); the call-site keys — ``call_construct``,
  ``callee_name``, ``call_arg_shape``, the ADR-0064 call facts such as
  ``qualifier`` and ``argument_count``, and others — are scoped to
  :func:`call_family_edge_types` (``calls`` / ``instantiates``); the registry
  entries are the full list.

Drift detection
---------------

The set-literal AST walker in
:mod:`hypergumbo_core.axis_drift` is the wrong shape for meta keys —
meta keys are accessed via ``meta["..."]`` *subscripts* and
``meta.get("...")`` *method calls*, not declared as set literals
named ``*KEY*``. :mod:`hypergumbo_core.meta_write_discipline` (driven by
``scripts/check-meta-write-discipline``) is a subscript-WRITE linter for
``write_discipline`` arity. :mod:`hypergumbo_core.meta_key_coherence` is the
registration gate for WRITES (see "Coverage scope"). Neither inspects
``meta.get("...")`` READS, so a consumer's mistyped key -- problem 1 above
from the reading side -- is still not caught statically.
:func:`write_meta_key` raises on an unregistered key at runtime, for writes
routed through it. The registry remains the canonical vocabulary for
documentation, ADR cross-references, and the audit / fold trail.

Coverage scope
--------------

Checked: the ``Edge.meta key`` axis of the shrink-only ratchet in
``scripts/check-producer-axis-coherence`` (and
``test_producer_coherence.py::test_live_tree_producer_axis_ratchet``), fed by
:func:`hypergumbo_core.meta_key_coherence.unregistered_edge_meta_keys`:

- every key passed to ``Edge(...)`` / ``Edge.create(meta=...)`` must be
  registered on ``edge_meta``;
- every key written to any ``.meta`` after construction must be registered on
  some axis (the receiver's type is not known statically).

Its baseline holds one key, ``route_path``, written on openapi edges while
registered on ``symbol_meta``: a key cannot be declared on two axes.
(WI-lijaz)

Not checked: keys passed to ``Symbol(...)`` / ``Symbol.create(meta=...)``
(many of which are unregistered or registered only on ``edge_meta``), keys passed to an ``Entrypoint``
constructor, the axis of a post-hoc write, and reads. The writes the gate
cannot enumerate are pinned by equality in
``tests/test_meta_key_coherence.py``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final


AXIS_SYMBOL_META: Final[str] = "symbol_meta"
AXIS_EDGE_META: Final[str] = "edge_meta"
AXIS_ENTRYPOINT_META: Final[str] = "entrypoint_meta"

VALID_AXES: Final[frozenset[str]] = frozenset({
    AXIS_SYMBOL_META,
    AXIS_EDGE_META,
    AXIS_ENTRYPOINT_META,
})


# ----------------------------------------------------------------------
# INV-hazov: write discipline — how many writers may reach this key, and
# what happens when a second one does.
#
# The axis above answers "which keys may exist" and "what vocabulary do
# their values draw from". It is blind to ARITY by construction: a
# last-writer-wins overwrite is a correctly spelled assignment of a
# registered key (INV-virat). This second declaration is the arity answer.
# ----------------------------------------------------------------------

#: Exactly one writer can reach this key on any given record. A second
#: writer with a DIFFERENT value is a violation of the declaration, so the
#: chokepoint raises rather than silently picking a winner. Writers that
#: partition (per-language analyzers each stamping their own symbols) are
#: single-writer per record even though many modules assign the key — say
#: so in ``discipline_note``.
DISCIPLINE_SINGLE_WRITER: Final[str] = "single_writer"

#: Several writers contribute independently true facts. The chokepoint
#: folds by key and keeps the UNION. Under-reporting is the failure that
#: matters here; over-reporting is merely noisy.
DISCIPLINE_MERGE_UNION: Final[str] = "merge_union"

#: A producer stamps a fact a later consumer-time pass must not displace
#: (e.g. a catalogue row must not erase bash's ``command_launch`` opacity
#: stamp; INV-virat). First writer wins; the chokepoint refuses the overwrite.
DISCIPLINE_PRODUCER_PRIMARY: Final[str] = "producer_primary"

#: No claim has been made. This is the DEFAULT on purpose: declaring
#: ``single_writer`` wrongly buys a false assurance, which is worse than
#: no assurance (a mislabelled row buys a ``confirmed``; INV-faput).
#: ``unaudited`` keys are counted as visible debt by
#: ``check-meta-write-discipline`` rather than hidden behind a permissive
#: default, and a key that a second writer can DEMONSTRABLY reach is
#: refused this state by the static check.
DISCIPLINE_UNAUDITED: Final[str] = "unaudited"

#: A later writer DELIBERATELY replaces an earlier one because its value is
#: strictly better, and the earlier writer's safety-relevant fact survives
#: on a sibling key. Behaviourally identical to an unguarded assignment —
#: the difference is epistemic, and that is the whole point: somebody looked
#: and concluded the overwrite is correct. Mirrors the
#: ``# axis: free-text — <justification>`` precedent, and carries the same
#: mandatory-justification friction so it cannot become a drive-by escape
#: hatch from a real audit.
DISCIPLINE_REFINES: Final[str] = "refines"

WRITE_DISCIPLINES: Final[frozenset[str]] = frozenset({
    DISCIPLINE_SINGLE_WRITER,
    DISCIPLINE_MERGE_UNION,
    DISCIPLINE_PRODUCER_PRIMARY,
    DISCIPLINE_REFINES,
    DISCIPLINE_UNAUDITED,
})

#: The declarations that assert something and therefore owe a justification.
DISCIPLINES_REQUIRING_A_NOTE: Final[frozenset[str]] = frozenset({
    DISCIPLINE_MERGE_UNION,
    DISCIPLINE_PRODUCER_PRIMARY,
    DISCIPLINE_REFINES,
})


@dataclass(frozen=True)
class MetaKeySpec:
    """A single ``Symbol.meta`` / ``Edge.meta`` key and its axis."""

    name: str
    axis: str
    description: str
    # ADR-0038 ruling 2: for an ``edge_meta`` key whose applicability varies by
    # ``Edge.edge_type``, declare the two edge-type sets — ``applicable`` (a
    # ``None`` value means "missing data, fix the emitter") and ``na`` (a
    # ``None`` value means "the question does not arise"). Both stay ``None``
    # for keys that apply uniformly. ``access_mode`` declares a COMPLETE
    # census: every canonical edge type is classified, applicable plus
    # na == 25 (INV-tibob, WI-pusuv).
    applicable_edge_types: frozenset[str] | None = None
    na_edge_types: frozenset[str] | None = None
    # INV-hazov: the arity answer. Defaults to ``unaudited`` so an omitted
    # declaration never reads as "only one writer" — see the constants above.
    write_discipline: str = DISCIPLINE_UNAUDITED
    # Mandatory for ``merge_union`` / ``producer_primary``: name the writers
    # and say which one is authoritative. A discipline nobody can audit is a
    # pinky-swear with a field name.
    discipline_note: str = ""
    # INV-vukiv: does this key's value VARY BY CALL SITE? ``deduplicate_edges``
    # keeps one edge per ``(src, dst, edge_type)``; a per-site key on the
    # survivor would otherwise report one arbitrary site's value as the whole
    # relationship's. Declared keys collapse under the ``call_arg_shape`` rule
    # generalized: the singular key survives ONLY if every collapsed site
    # agreed, and the distinct values move to ``<name>_values`` when they did
    # not. ``write_discipline`` answers a DIFFERENT question — how many
    # PRODUCERS write the key — and the two are orthogonal: ``io_mode`` has one
    # producer and many sites.
    per_call_site: bool = False


# WI-toruz / INV-lalad: the CALL FAMILY — the edge types on which a call
# construct can appear, i.e. the edge types that carry an invocation.
# ``instantiates`` is a member because a constructor call IS a call: data
# passed to it crosses into a callable exactly as through ``calls``. Declared
# ONCE here and read by both ``call_construct``'s ``applicable_edge_types``
# and :func:`call_family_edge_types`, so consumers do not keep private copies
# that can disagree (the defect INV-nosoz names for the inheritance family).
#
# NOT a general-purpose "taint cares about this" set: consumers legitimately
# add their own extras (taint carries ``module_attr_ref`` per WI-lokuv and
# ``dispatches_to`` per INV-zuhig, neither of which is a call construct).
# Union with those; never replace them.
_CALL_FAMILY_EDGE_TYPES: Final[frozenset[str]] = frozenset({
    "calls",
    "instantiates",
})


# ADR-0038 ruling 2: the ``access_mode`` per-edge-type applicability matrix.
# APPLICABLE — a ``None`` value counts as missing data (fix the emitter).
# DECLARED-N/A — a ``None`` value means the question does not arise (the
# dataflow annotate passes skip these; a constructor call ``instantiates`` is
# not an access).
#
# CENSUS COMPLETE: every value of ``edge_types.all_edge_type_names()`` (25,
# all on the ``relationship`` axis) is classified here, applicable XOR N/A —
# enforced by ``test_access_mode_matrix_total_census_complete`` (INV-tibob,
# WI-pusuv). Per an owner ruling the residual types below are N/A-now, so no
# applicable type is silently 0%-populated (the WI-nibis close-check
# discipline):
#   * ``subprocess_calls`` — a subprocess invocation IS a call whose access the
#     question COULD arise for, but no emitter stamps access_mode on it today,
#     so it is N/A-now. RE-EVAL TRIGGER: reclassify to APPLICABLE if/when the
#     subprocess linker stamps access_mode on these edges (the ADR-0038
#     "per-analyzer as dataflow support matures" precedent).
#   * ``data_flows_to`` — the ADR-0015 dataflow relationship carries value
#     PROPAGATION + DIRECTION (the ``data_direction`` key, ADR-0038 ruling 3),
#     not state access; the access question does not arise → N/A. (``crypto_flow``
#     is folded into it and is not a registry type.)
#   * ``constrains`` / ``defines_target`` / ``includes`` / ``links`` /
#     ``module_exports`` / ``sources`` / ``wraps`` — structural / dependency /
#     export / inclusion relationships, not accesses → N/A (same shape as the
#     structural N/A types listed first in the set below).
# Keeping these sets axis-pure still matters for the ``check-edge-type-drift``
# strict linter — they are named ``*_EDGE_TYPES`` on purpose so the linter DOES
# watch them, so every member must be a relationship (or pending) axis value.
_ACCESS_MODE_APPLICABLE_EDGE_TYPES: Final[frozenset[str]] = frozenset({
    "calls", "references", "module_attr_ref", "event_publishes",
})
_ACCESS_MODE_NA_EDGE_TYPES: Final[frozenset[str]] = frozenset({
    # Structural, dependency and constructor edge types (ADR-0038 ruling 2;
    # INV-tibob):
    "contains", "decorated_by", "depends_on", "depends_on_manifest",
    "dispatches_to", "extends", "implements", "imports", "inherits",
    "overrides", "uses", "instantiates",
    # The residual relationship types, all N/A-now (subprocess_calls carries
    # a re-eval trigger; see above; WI-pusuv):
    "constrains", "data_flows_to", "defines_target", "includes", "links",
    "module_exports", "sources", "subprocess_calls", "wraps",
})


_BASE_META_KEYS: Final[tuple[MetaKeySpec, ...]] = (
    # ------------------------------------------------------------------
    # Edge.meta — Wave 5 framework-dispatch fold residues (ADR-0028).
    # Per audit-findings 0014, the framework-specific evidence types
    # fold to canonical inference + one of these meta keys.
    # ------------------------------------------------------------------
    MetaKeySpec("framework_dispatch", AXIS_EDGE_META,
                "The framework-or-generic dispatch convention that "
                "produced this edge — ONE coherent axis ('which dispatch "
                "convention recovered this edge'), per ADR-0028 Cluster 28C "
                "('framework-dispatch convention') and spec §9. Values are "
                "convention identifiers: framework-specific compounds "
                "('django_orm', 'kafka_streams', 'vue_component', "
                "'tauri_invoke') AND framework-agnostic dispatch mechanisms "
                "('registry_dispatch', 'middleware_chain', 'npm_package'). "
                "NOT a bare-framework-name axis — that reading misreads "
                "audit-findings 0014's '<framework_name>' shorthand (INV-junid). "
                "Distinct from 'detection_pattern' (pattern-shape match "
                "heuristics — HOW an edge was string/name/URL-matched, not "
                "which convention dispatches it). Pure provenance: zero "
                "production consumers read this key; promote to a typed "
                "Edge.framework field ONLY if a consumer materializes "
                "(ADR-0028 OQ2, declined 2026-07-05; ADR-0024 rule 3 threshold "
                "= ≥3 distinct values OR ≥2 producers). Fold residue per "
                "audit-findings 0014 / WI-kagik Wave 5."),
    MetaKeySpec("detection_pattern", AXIS_EDGE_META,
                "Pattern-shape inference heuristic that produced "
                "this edge (e.g. 'abi_name_match', 'jni_naming', "
                "'implicit_convention') — names HOW the edge was "
                "string/name/URL/regex-matched. Distinct from "
                "'framework_dispatch' (which dispatch convention produced "
                "the edge, not how it was matched). Fold residue per "
                "audit-findings 0014 §'detection_pattern partition'."),
    MetaKeySpec("call_construct", AXIS_EDGE_META,
                "Source-language construct that produced this call-family "
                "edge (e.g. 'method', 'function', 'pipe', 'application'). "
                "Not only calls: 'constructor' and 'assignment' (a handler "
                "registration, ``ws.onmessage = h``) are constructs that "
                "produce a call-family edge without being call syntax. It "
                "names an observed construct, never the inference pathway "
                "(``evidence_type``), the detector that found the site, or a "
                "resolution status. The values are DECLARED: "
                "``call_constructs.CALL_CONSTRUCT_VALUES`` is the allowlist, "
                "and each value states the io-primitive kind (ADR-0059) of the "
                "row it reaches. Fold residue per "
                "audit-findings 0012 / WI-nibis Wave 4. Scoped to the CALL "
                "FAMILY -- ``calls`` and ``instantiates`` -- declared on "
                "``applicable_edge_types`` below rather than asserted in this "
                "sentence, because a scope that lives only in prose cannot be "
                "checked and this one drifted (WI-toruz). ``instantiates`` is "
                "in scope: it is a member of the call family, and a "
                "construction's stub states its construct before anything "
                "resolves it. On a ``calls`` edge, 'constructor' says the call "
                "runs the initializer a construction selected (the "
                "construction's ``instantiates`` edge names the type); the "
                "endpoints do not say so, since an explicit or a delegating "
                "call of an initializer has the same kinds. PER CALL SITE: a bare ``get()`` and "
                "``s.get()`` in one caller fold into one edge, and no one "
                "construct is true of both; readers ask every site "
                "(``call_constructs.site_constructs``).",
                applicable_edge_types=_CALL_FAMILY_EDGE_TYPES,
                per_call_site=True),
    MetaKeySpec("callee_name", AXIS_EDGE_META,
                "The callee's name at FULL FIDELITY, as the producer saw it "
                "at the call site -- the lossless home ADR-0036 Ruling 1 "
                "designates. The id's name slot is deliberately LOSSY (names "
                "containing ':' fold to '.') because the id is a "
                "location-addressed key, not a fidelity surface, and Ruling 1 "
                "says in as many words that consumers needing the exact name "
                "MUST read it from elsewhere and never re-derive it from the "
                "id. Until this key existed there was no elsewhere for an "
                "unresolved external: an Objective-C selector "
                "(writeToFile:atomically:) ENDS in a colon, so the id's "
                "second-to-last token was the EMPTY STRING, the boundary node "
                "synthesised from that id had name='', and the selector "
                "existed nowhere in the output (INV-divuf / WI-nakut). "
                "Stamped on EVERY edge make_unresolved_edge builds, including "
                "the cell where WI-huzuv correctly withholds dst_ref because "
                "the module is unknown -- carrying the name in dst_ref "
                "sometimes and here otherwise would give one fact two homes.",
                applicable_edge_types=_CALL_FAMILY_EDGE_TYPES,
                write_discipline=DISCIPLINE_SINGLE_WRITER,
                discipline_note=(
                    "Sole writer: analyze.base.make_unresolved_edge, the "
                    "factory all 57 unresolved-external call sites route "
                    "through. Nothing refines or displaces it -- it records "
                    "what the producer saw, so a later pass 'improving' it "
                    "would be recording a different fact under one name.")),
    MetaKeySpec("callee_token", AXIS_EDGE_META,
                "Where the callee's NAME is written at this call site: "
                "``[line, column]``, the line 1-indexed like ``Edge.line`` and "
                "the column 0-indexed in UTF-8 bytes from the start of the "
                "line (the unit tree-sitter reports). The token is the called "
                "name itself: ``load`` in ``store.load(k)``, the second "
                "``foo`` in ``this.foo.foo()``, ``Track`` in ``@Track()``. "
                "``Edge.line`` is where the call EXPRESSION starts, which for "
                "a call written over several lines (``store`` on one line, "
                "``.load(k)`` on the next) is not the token's line. Two "
                "producers' accounts of one call agree on it exactly, which "
                "is what lets a pass ask a semantic backend about the very "
                "token the syntax arm saw, with no name and no line-only "
                "match in between. Written by "
                "the JavaScript / TypeScript, Go, Python, Java, Kotlin and "
                "Rust analyzers on each ``calls`` edge "
                "of a call expression whose callee the token names (not on an "
                "edge reached through another name, ``const h = f; h()``, and "
                "not for a callee form that writes no name, a computed member "
                "``obj['m']()``), by the JavaScript / TypeScript analyzer on "
                "the unresolved ``instantiates`` edge of a ``new`` expression "
                "(the constructed name's token, when it spells the name "
                "constructed), by the shared "
                "SCIP ingest on its ``calls`` "
                "edges for a producer that asks for it (scip-typescript). An "
                "edge of a backend that does not ask for it carries the "
                "token's LINE as its own line, so a stub that states a token "
                "is also met on the token's line "
                "(``ir.call_meeting_lines``). PER "
                "CALL SITE: two calls of one name from one caller leave "
                "``callee_token_values``.",
                applicable_edge_types=_CALL_FAMILY_EDGE_TYPES,
                per_call_site=True),
    MetaKeySpec("call_arg_shape", AXIS_EDGE_META,
                "What the arguments at this call site CAN carry. One value "
                "today: 'literal_only' -- every positional and keyword "
                "argument is a literal constant, or there are no arguments at "
                "all. INV-fubag, and it exists to be a PROOF rather than a "
                "heuristic: taint models a flow as the tainted value being an "
                "argument to the sink call or its receiver, so a call passing "
                "only literals has nothing that could be the tainted value. "
                "Measured cost of not having it (docs/measurements/0003): 24 "
                "of 34 adjudicated false positives were sink calls with no "
                "arguments at all -- tempfile.TemporaryDirectory(), "
                "TemporaryFile(), NamedTemporaryFile(delete=True). "
                "ABSENCE IS THE CONSERVATIVE READING and is load-bearing: "
                "producers stamp this ONLY when they can prove the argument "
                "list is all-literal, so every un-stamped call -- including "
                "every edge in every behavior map written before this key "
                "existed -- keeps flowing. A default that silenced findings "
                "would make this a false-negative generator on a security "
                "analysis. Sparse by convention for the same reason: stamping "
                "'dynamic' on every call edge would say nothing absence does "
                "not already say, at the cost of a key on every edge of every "
                "map. Scoped to the CALL FAMILY -- the question does not "
                "arise for an edge that is not an invocation.",
                applicable_edge_types=_CALL_FAMILY_EDGE_TYPES,
                per_call_site=True),
    MetaKeySpec("call_locality", AXIS_EDGE_META,
                "File-locality of a call edge — whether caller and "
                "callee live in the same source file ('same_file') or "
                "different files ('cross_file'). A SEPARATE axis from "
                "``call_construct`` (which names the syntactic call "
                "shape): INV-vakaf split this out after bash/objc were "
                "found smuggling 'cross_file' through ``call_construct``. "
                "Sparse by convention: set to 'cross_file' on "
                "boundary-crossing calls; ABSENT means same-file (the "
                "common case)."),
    MetaKeySpec("call_kind", AXIS_EDGE_META,
                "Specialized call type for Cluster E sub-case (a) "
                "reclassifications (e.g. 'abi', 'subprocess', "
                "'db_query'). Fold residue per audit-findings 0010."),
    MetaKeySpec("mechanism", AXIS_EDGE_META,
                "Dispatch/call mechanism on a ``dispatches_to`` or ``calls`` "
                "edge — names HOW the dispatch/call is wired when the canonical "
                "``edge_type`` alone is too coarse. Current value space: "
                "'otp_call' / 'otp_cast' (Elixir/Erlang GenServer synchronous "
                "call vs asynchronous cast, folded from the former "
                "otp_call/otp_cast edge_types per WI-rorul); 'callback' "
                "(Elixir/Erlang behaviour + Rails callbacks, folded from "
                "``invokes_callback`` per audit-findings 0017); 'kernel_launch' "
                "(CUDA kernel launch, folded from ``kernel_launch``); 'template' "
                "(Vue template→method call, folded from ``template_calls``, and "
                "an Angular template's binding → component member). "
                "Distinct from ``framework_dispatch`` (framework name, e.g. "
                "'otp_genserver') and ``call_construct`` (call-edge syntactic "
                "shape)."),
    MetaKeySpec("ref_construct", AXIS_EDGE_META,
                "Source-language construct on a reference-FAMILY (non-call) "
                "edge (``references`` / ``includes`` / ``extends`` / "
                "``depends_on`` / ``contains`` / ``data_flows_to``) where the "
                "canonical ``edge_type`` alone is too coarse. Value space: "
                "'jsx' (JSX render), 'template_element' (Angular template → the "
                "component one of its elements is), "
                "'script_src' (HTML ``<script src=...>``), "
                "'websocket_endpoint' (WebSocket endpoint connectivity), "
                "'event_emit' (Solidity event emission), 'dispatch_table' "
                "(C/C++ dispatch-table reference); and — from the ADR-0023 "
                "endpoint_shape fold-tail (audit-findings 0017, WI-pumav) — "
                "'markdown_link', 'rdf_vocabulary', 'association' (Ruby "
                "ActiveRecord), 'build_tag_alternative' (Go build tags), "
                "'view_render' (controller or component→template), 'template' (Twig/Blade "
                "extends/includes), 'puppet_class', 'sass_mixin', "
                "'dockerfile_stage' (Docker FROM..AS), 'puppet_require', "
                "'puppet_notify', 'crypto' (crypto write→read on "
                "``data_flows_to``); and — from the resolver/OpenAPI/RPC "
                "family fold (audit-findings 0016, WI-sumik) — "
                "'graphql_resolver_type' (a GraphQL ``@Resolver(() => Type)`` "
                "declaration-time association) and 'openapi_operation' (an "
                "OpenAPI spec operation referencing its realizing route "
                "handler, direction-preserving); and -- per WI-diruk -- "
                "'method_group' (a C# method group, ``Action h = Handle;`` or "
                "``items.ForEach(Process)``, which REFERENCES a method without "
                "invoking it; it was emitted on ``call_construct`` until the "
                "concept audit found it on ``references`` edges, where a call "
                "construct cannot belong). Renamed from ``construct`` "
                "per INV-lajov "
                "to disambiguate from the sibling ``call_construct`` (which "
                "names the call SHAPE on the CALL family -- ``calls`` and "
                "``instantiates``, see that key's ``applicable_edge_types``): "
                "distinct vocabularies, distinct edge families. INV-lajov "
                "originally wrote 'zero overlap' here on the strength of a "
                "corpus measurement in which every observed ``call_construct`` "
                "sat on a ``calls`` edge; that described the sample rather "
                "than the field, and was already false by five "
                "``constructor``-on-``instantiates`` sites (WI-toruz)."),
    MetaKeySpec("refresh", AXIS_EDGE_META,
                "Boolean flag on a ``depends_on`` edge marking an ordering "
                "dependency that ALSO triggers a refresh-on-change of the dst "
                "(Puppet ``notify``, folded from the former ``notifies_resource`` "
                "edge_type per audit-findings 0017). Present-and-true only on "
                "the refresh subset; a plain ordering ``depends_on`` (e.g. "
                "Puppet ``require``, ``ref_construct='puppet_require'``) omits "
                "it. Makes the require-vs-notify distinction queryable without "
                "a distinct edge type; no consumer branches on it yet."),
    MetaKeySpec("receiver", AXIS_EDGE_META,
                "Call-site receiver classification: a per-language "
                "fold-residue label (audit-findings 0012) emitted only by "
                "analyzers whose call syntax carries receiver flavor "
                "(Ruby / Go / C# / Rust / Swift / Solidity), hence ABSENT on "
                "corpora that lack those languages (e.g. a pure-Python tree). "
                "Producer vocabulary: 'bare' (implicit receiver), 'self' "
                "(Ruby self.m), 'external' / 'constant_external' / 'stdlib' "
                "(receiver resolves outside the module), 'typed_field' / "
                "'typed_var' (receiver has a known type), "
                "'qualified' (Type::method named at the call site), "
                "'field_chain' (chained field-access receiver), 'generic' "
                "(receiver present but unclassified). The one consumer that "
                "branches on it is the magnet detector, which places every "
                "value in receiver_blind_magnets.RECEIVER_IDENTIFIES_TARGET "
                "(test_receiver_vocabulary_partition fails on an unplaced "
                "value). NOTE: this key "
                "mixes a resolution CLASS (bare / external / typed / generic) "
                "with an expression SHAPE (field_chain). Its old trigger -- "
                "split if a consumer queries the two independently -- fired "
                "(method_call_recovery branches on field_chain alone) and was "
                "re-verdicted OK in the WI-kosup sweep (WI-mujug, 2026-10-28): "
                "both readers' value sets match the producers' and the "
                "partition test guards it. Re-evaluate (split into "
                "receiver_class + receiver_shape) when a consumer needs the "
                "CLASS of a field_chain receiver, which one value cannot "
                "carry (WI-daruz). Disambiguates ``ast_call`` + "
                "``call_construct=method`` edges. PER CALL SITE, for the "
                "reason ``call_construct`` is.",
                per_call_site=True),
    # ``resolved_by`` itself is a FIELD of ``Edge`` (ADR-0064, open question 2;
    # a key named like a field of its own dataclass is refused by
    # ``test_no_meta_key_collides_with_typed_field``). Its companion stays a
    # key, hand-declared because the field is not in this registry for
    # ``_per_call_site_values_specs`` to derive it from.
    MetaKeySpec("resolved_by_values", AXIS_EDGE_META,
                "Every distinct ``Edge.resolved_by`` among the call sites that "
                "collapsed into this edge, sorted, capped at "
                "``ir._CALL_LINES_CAP``. Written ONLY when the values "
                "disagreed (by ``ir._absorb_call_site`` when collapsed sites "
                "disagree, and by ``ir._absorb_same_site`` when two "
                "producers' accounts of one site do), in which case the "
                "edge's ``resolved_by`` is null: one site's value would be stated of "
                "the whole relationship (INV-vukiv). A site that carried no "
                "mark is listed as ``null``, sorted first and never capped "
                "away (INV-rajak). Absence of this key means every collapsed "
                "site agreed.",
                applicable_edge_types=_CALL_FAMILY_EDGE_TYPES,
                write_discipline=DISCIPLINE_SINGLE_WRITER,
                discipline_note=(
                    "Sole writer: ir._absorb_per_call_site_key, reached "
                    "through ir._absorb_call_site at every collapse of sites "
                    "(deduplicate_edges, apply_external_id_remap and the "
                    "merge pass) and through ir._absorb_same_site where the "
                    "merge pass folds a second producer's account of one "
                    "site. finalize._drop_resolution_mark REMOVES it from an edge "
                    "whose verdict is unresolved.")),
    MetaKeySpec("resolution_quality", AXIS_EDGE_META,
                "Pathway-quality label on ``ast_call`` edges "
                "(e.g. 'recovery', 'ambiguous'), ORTHOGONAL to "
                "``Edge.is_resolved``. It names uncertainty in the "
                "resolution *pathway* (heuristic line-proximity vs. direct "
                "binding), NOT target locality — in-repo-ness lives on "
                "``is_resolved`` (ADR-0037 ruling 1/3), and resolution "
                "certainty proper lives in ``confidence`` / ``evidence_type`` "
                "(ADR-0028). A recovery edge to a real in-repo method is "
                "correctly ``is_resolved=True`` with "
                "``resolution_quality='recovery'``. INV-tadup added "
                "'chained_return_type' (Go: the receiver's type came from a "
                "chained call's return type) — it named a resolution MECHANISM "
                "and was being smuggled through ``call_construct``, which is "
                "the syntactic-construct axis. INV-mumov added 'accessor_name' "
                "(Python/Django: the module slot was filled from a relation- "
                "accessor NAME or manager-returning property NAME (WI-valav) the project's models "
                "declare, with NOTHING known about the root) for the same reason — it was shipping "
                "as 'type_inferred', indistinguishable from a receiver typed "
                "off a resolved class, and the difference is load-bearing: "
                "``verify_claims.accessor_name_receiver_sites`` reads it back "
                "so a CLEAN security verdict stays qualified instead of going "
                "silent about calls whose typing rests on a name."),
    # ------------------------------------------------------------------
    # Edge.meta — protocol / bridge / dispatch vocabularies
    # (PROTOCOL_KINDS and BRIDGE_KINDS in edge_types.py enumerate the
    # value vocabularies).
    # ------------------------------------------------------------------
    MetaKeySpec("protocol", AXIS_EDGE_META,
                "Wire-level protocol on ``calls`` edges that absorb "
                "the IPC family (e.g. 'abi', 'ipc', 'ipc_event'), and on "
                "``implements`` edges for protocol-contract implementations "
                "folded from the resolver/OpenAPI/RPC family (audit-findings "
                "0016, WI-sumik): a GraphQL resolver satisfying a schema field "
                "carries 'graphql'; a Go method satisfying a proto RPC carries "
                "'grpc'. Value vocabulary tracked at "
                "``edge_types.PROTOCOL_KINDS``; per "
                "ADR-0023 Phase 4b precedent."),
    MetaKeySpec("bridge_kind", AXIS_EDGE_META,
                "FFI / native-bridge mechanism on ``calls`` edges "
                "that absorb the bridge family (e.g. 'cgo', 'napi', "
                "'wasm', 'ffi'). Value vocabulary tracked at "
                "``edge_types.BRIDGE_KINDS``."),
    MetaKeySpec("dispatch_kind", AXIS_EDGE_META,
                "Dispatch shape on ``dispatches_to`` edges (e.g. "
                "'route', 'di_register', 'di_resolve', 'annotated', "
                "'listener', 'receiver'). "
                "Fold residue from ADR-0023 Phase 4b dispatch / "
                "publish family."),
    MetaKeySpec("channel_kind", AXIS_EDGE_META,
                "Channel shape on event / message edges "
                "(e.g. 'websocket', 'message_queue', 'crdt')."),
    MetaKeySpec("channel", AXIS_EDGE_META,
                "Logical dataflow channel / conduit the data flows through "
                "on a dataflow-family edge — a message topic "
                "(``event_publishes``), IPC channel, CRDT document, crypto "
                "primitive, etc. The CONDUIT referent ONLY (WI-pozom): a "
                "WebSocket route path uses ``url_path`` and a dispatch target "
                "is the edge ``dst`` — never ``channel``. The transport "
                "family is on the co-occurring ``channel_kind`` key."),
    MetaKeySpec("url_path", AXIS_EDGE_META,
                "URL / route path on a protocol-boundary edge (e.g. a "
                "WebSocket endpoint path, or a cross-language WS "
                "client→server route). Distinct from ``channel`` (the "
                "dataflow conduit/topic) per WI-pozom."),
    MetaKeySpec("ffi_mechanism", AXIS_EDGE_META,
                "FFI mechanism for cross-language bridges where "
                "``bridge_kind`` is too coarse (e.g. specific "
                "JNI / WASM-bindgen / luajit-ffi variants)."),
    # ------------------------------------------------------------------
    # Edge.meta — I/O boundary annotations.
    # ------------------------------------------------------------------
    MetaKeySpec("io_primitive", AXIS_EDGE_META,
                "Fully-qualified IO primitive matched at the "
                "boundary (e.g. 'os.open', 'socket.socket'). Set on "
                "io_boundary edges by "
                "``io_boundary.compute_boundary_map``.",
                write_discipline=DISCIPLINE_REFINES,
                discipline_note=(
                    "TWO writers. bash.py stamps a bare command name at "
                    "analysis time; io_boundary.tag_io_boundaries later "
                    "replaces it with the catalogue's qualified name, which "
                    "is strictly more precise. The overwrite is INTENDED and "
                    "loses nothing safety-relevant: the producer's OPACITY "
                    "fact does not live here, it lives on io_boundary "
                    "(producer_primary) and io_boundaries (merge_union), "
                    "both of which retain command_launch. Re-evaluate if any "
                    "consumer ever branches on io_primitive to decide "
                    "whether a crossing is opaque."
                )),
    MetaKeySpec("io_unvouched", AXIS_EDGE_META,
                "``True`` when the catalogue row that classified this call "
                "(``io_primitive``) is a COMMUNITY row hypergumbo does not "
                "vouch for (ADR-0047 / ADR-0061 ruling 3); absent when the "
                "row is built-in or the user's. io-boundaries carries it to "
                "each chain as ``unvouched``, so a reader can tell the "
                "detection apart from verify-claims' coverage, where the "
                "same call stays unexamined (WI-tobit). Written by "
                "``io_boundary.tag_io_boundaries``, consumer-time only.",
                write_discipline=DISCIPLINE_SINGLE_WRITER),
    # ------------------------------------------------------------------
    # Edge.meta — call-site annotations: bash's synthesized redirection /
    # expansion edges, plus other analyzers' per-site I/O and escape stamps.
    # Keys that vary PER CALL SITE are declared ``per_call_site`` so the
    # edge-dedup collapse keeps every site's value (INV-vukiv).
    # ------------------------------------------------------------------
    MetaKeySpec("unfollowed_construct", AXIS_EDGE_META,
                "INV-nohob: the construct at this call site through which "
                "a value leaves where taint can follow it, stamped by c.py: "
                "'out_parameter_call' (the callee writes through a pointer "
                "parameter), 'non_local_store' (a copy-family call whose "
                "destination is the caller's pointer parameter or a name the "
                "caller does not declare), 'macro_call' (a function-like "
                "macro, whose expansion the call graph does not see) or "
                "'variadic_call' (arguments in a project function's `...` "
                "tail). Read by taint.find_unfollowed_escapes: a source value "
                "the walk finds reaching such a site withholds every clean "
                "verdict on the source's label. PER CALL SITE: one callee is "
                "an out-parameter call from one site and a plain call from "
                "none other, but a macro or a copy target varies by site.",
                per_call_site=True,
                write_discipline=DISCIPLINE_SINGLE_WRITER,
                discipline_note=(
                    "c.py is the only writer, in its pass-2 call arm; "
                    "taint.find_unfollowed_escapes is the only reader."
                )),
    MetaKeySpec("io_target_kind", AXIS_EDGE_META,
                "What KIND of thing a call site's I/O target is, where the "
                "catalogue row cannot tell: 'host_path' (a place in a "
                "filesystem), 'null_device' (a kernel sink that discards), "
                "'std_stream' (/dev/stdout, /dev/stderr, /dev/fd/N — a real "
                "crossing, but a logging one rather than a filesystem one), "
                "'in_memory' (WI-lipis: the bytes never left the process — a "
                "`bufio.NewScanner(strings.NewReader(s))` wraps a buffer, not "
                "a channel), 'pipe' (WI-suhug: a channel whose far end is "
                "ANOTHER PROCESS — `cmd.StdinPipe()`, `os.Pipe()`), "
                "'net_stream' (WI-suhug: a connection or a response writer), "
                "or "
                "'unresolved' (a variable target; a real write to a place the "
                "analyzer cannot name). The kind names the TARGET, not the "
                "direction: `io_boundary` maps it to a boundary in the "
                "asker's direction (`_READ_TARGET_KIND_BOUNDARY` / "
                "`_WRITE_TARGET_KIND_BOUNDARY`), so one 'std_stream' is an "
                "`ipc_recv` for a reader and a `logging` for a writer. INV-nular: `redirect.>` is ONE "
                "catalogue row whose boundary depends on the target at the "
                "call site, exactly as `builtins.open`'s depends on the mode, "
                "so the discriminator is stamped by the analyzer and read by "
                "`io_boundary.classify_call`. Measured: without it, "
                "`echo \"$API_KEY\" > /dev/null` returned `violated` against "
                "a fs_write must-not-exist claim. PER CALL SITE for the same "
                "reason `redirect_target` is.",
                per_call_site=True,
                write_discipline=DISCIPLINE_SINGLE_WRITER,
                discipline_note=(
                    "TWO writers over DISJOINT edges, which is what this "
                    "discipline permits and io_mode's two analyzer families "
                    "already do. bash.py's _redirect_edge stamps it on "
                    "redirect edges, in the same dict literal as "
                    "redirect_target. go.py's _go_wrapped_handle_kind stamps "
                    "it on handle-wrapper call edges (WI-lipis) and, since "
                    "WI-suhug, on write call edges (fmt.Fprint*, "
                    "io.WriteString) from the writer argument — a "
                    "`bufio.NewScanner` edge is never a bash redirect, so no "
                    "edge can receive both. The note previously read 'sole "
                    "writer: bash.py' and anticipated exactly this second "
                    "writer; it went stale when one arrived. A THIRD, WI-punar: "
                    "js_ts.py's _stamp_listener_event_crossing stamps "
                    "'in_memory' on event-listener call edges "
                    "(`process.on('uncaughtException', h)`) whose event "
                    "carries nothing from outside the process -- javascript "
                    "edges, so disjoint from both. And java.py: on stream READ "
                    "edges from the receiver's binding (WI-tusav), and "
                    "'std_stream' on a PrintStream method call whose receiver "
                    "is System.out / System.err (WI-dorus) -- java edges, and "
                    "no edge is both a read and a write. kotlin.py and "
                    "scala.py stamp the same 'std_stream' on the same "
                    "PrintStream calls in their own languages (WI-rabum, the "
                    "rule shared through jvm_implicit_imports) -- kotlin and "
                    "scala edges, disjoint from every writer above."
                )),
    MetaKeySpec("attr_carrier", AXIS_EDGE_META,
                "On a `module_attr_ref` edge: the CALL at whose argument, "
                "keyword or receiver position the attribute was used, as "
                "`<callee as spelled>@<call line>` -- `print@7` for "
                "`print(k, file=sys.stderr)`, `io.WriteString@12` for "
                "`io.WriteString(os.Stderr, k)`, `System.out.println@4` for "
                "the receiver form. Absent for a use outside any call "
                "(`out = sys.stderr`). INV-hopib: a stream-object row's sink "
                "was matched wherever the object was used, so one write was "
                "two findings and one of them named a sink with no arguments "
                "and no receiver. taint drops the stream's sink site when "
                "every use is carried by a call that is itself a matched sink "
                "in the same zone (`_subsume_sink_sites`), and a surviving "
                "stream finding names its carriers (`sink_carriers`). PER CALL "
                "SITE: one function writes `sys.stderr` through `print` on one "
                "line and `json.dump` on the next, and only the first is a "
                "sink; a collapsed edge's `attr_carrier_values` keeps both, "
                "with `None` for an uncarried use.",
                per_call_site=True,
                write_discipline=DISCIPLINE_SINGLE_WRITER,
                discipline_note=(
                    "TWO writers over DISJOINT edges, the io_target_kind "
                    "shape: py.py's module-attribute pass stamps python "
                    "edges, and base.emit_module_attribute_refs stamps the "
                    "tree-sitter languages that pass it carrier node kinds "
                    "(go, java, javascript, kotlin, scala). No edge is "
                    "emitted by both."
                )),
    MetaKeySpec("redirect_target", AXIS_EDGE_META,
                "The path (or `<unresolved>`) a shell redirection writes to "
                "or reads from — the `/etc/cron.d/pwned` in "
                "`echo x > /etc/cron.d/pwned`. Written by bash.py's "
                "file_redirect branch. PER CALL SITE, and the measurement "
                "that filed INV-vukiv: one function redirecting to /dev/null "
                "on one line and to /etc/cron.d/pwned on the next collapsed "
                "to a single edge reading '/dev/null', so the cron-dropper "
                "was reported as a write to the bit bucket.",
                per_call_site=True,
                write_discipline=DISCIPLINE_SINGLE_WRITER,
                discipline_note=(
                    "Sole writer: bash.py's _redirect_edge. No later pass "
                    "refines it — the DDG is where a `> \"$OUT\"` target "
                    "would be resolved, and that answer would be a different "
                    "fact under a different name."
                )),
    MetaKeySpec("redirect_target_resolved", AXIS_EDGE_META,
                "Whether ``redirect_target`` names a literal path rather than "
                "an unexpanded variable. Companion boolean so a consumer can "
                "tell 'wrote /tmp/x' from 'wrote somewhere I cannot name' "
                "without re-parsing the target. PER CALL SITE for the same "
                "reason ``redirect_target`` is.",
                per_call_site=True,
                write_discipline=DISCIPLINE_SINGLE_WRITER,
                discipline_note=(
                    "Sole writer: bash.py's _redirect_edge, stamped in the "
                    "same dict literal as ``redirect_target``."
                )),
    MetaKeySpec("redirect_origin_names", AXIS_EDGE_META,
                "The externally-derived variable names that can reach what "
                "the SHELL ITSELF contributes at a redirect — its target "
                "operand, a heredoc body the shell expands, and every "
                "producing stage's arguments. WI-zovuz: bash carries no "
                "dataflow, so a redirect-sink taint finding rested on "
                "reachability alone ('this file reads the environment "
                "somewhere AND reaches a function that writes somewhere'). "
                "Measured over 15 cohort repos, 28 of the 186 environment "
                "names read in the 69 files that also carry a write redirect "
                "can reach one; 48 of those files have none. An EMPTY list is "
                "a PROOF that no value this program holds crossed here, and "
                "`_sink_call_can_carry_taint` consumes it as such — an ABSENT "
                "key keeps the finding, because absence is the state of every "
                "map written before this key existed. PER CALL SITE for the "
                "same reason `redirect_target` is (INV-vukiv): two redirects "
                "in one function reach different names.",
                per_call_site=True,
                write_discipline=DISCIPLINE_SINGLE_WRITER,
                discipline_note=(
                    "Sole writer: bash.py's _redirect_edge, stamped in the "
                    "same dict literal as ``redirect_target`` from the "
                    "whole-file closure ``_redirect_origin_names`` computes "
                    "once per file. No later pass refines it."
                )),
    MetaKeySpec("env_var", AXIS_EDGE_META,
                "The variable name behind a synthesized environment read — "
                "the `API_KEY` in `$API_KEY`. Carried for the READER rather "
                "than for matching: bash's env_read catalogue is ONE row on "
                "the os.environ precedent, so the name never participates in "
                "the lookup. PER CALL SITE (INV-vukiv): `$HOME` then "
                "`$API_KEY` in one function collapsed to `env_var='HOME'`, "
                "which named the harmless read and dropped the secret one.",
                per_call_site=True,
                write_discipline=DISCIPLINE_SINGLE_WRITER,
                discipline_note=(
                    "Sole writer: bash.py's simple_expansion/expansion branch."
                )),
    MetaKeySpec("io_boundary", AXIS_EDGE_META,
                "Boundary classification on edges that cross an IO "
                "primitive (e.g. 'net_send', 'fs_read', "
                "'process_spawn'). Two-source field per the WI-fakuv / "
                "WI-puvun io-boundary REFRAME: the full value-space is "
                "CONSUMER-TIME-derived by ``io_boundary.compute_boundary_map`` "
                "from the ``io_primitives`` YAML catalogs and is NOT persisted "
                "(it is stamped in memory only by the ``io-boundaries`` / "
                "``verify-claims`` / ``slice --io-boundary`` paths). What "
                "survives into a persisted behavior map is only the analyzer "
                "producer-hints — currently just bash's ``command_launch`` "
                "(``bash.py``; bash has no ``io_primitives`` catalog so the "
                "analyzer stamps it directly), which is why the persisted "
                "field reads as ``command_launch``-only. Consumers that need "
                "the full classification must run ``compute_boundary_map`` "
                "rather than read the persisted meta key.",
                write_discipline=DISCIPLINE_PRODUCER_PRIMARY,
                discipline_note=(
                    "INV-virat verbatim. bash.py stamps command_launch "
                    "because a launched program's I/O is UNKNOWABLE to "
                    "static analysis; io_boundary.tag_io_boundaries then "
                    "matched a catalogue row and overwrote it, downgrading "
                    "an opaque crossing to an examined one and buying a "
                    "false confirm. The producer wins: opacity is a fact "
                    "about what the analyzer CANNOT see, so no amount of "
                    "catalogue knowledge refutes it. The INV-larol gate "
                    "survived this defect only because it reads raw_edges "
                    "while the tagger mutated an accidental shallow copy — "
                    "a safety property resting on an accidental copy is not "
                    "a safety property, which is what this declaration "
                    "replaces."
                )),
    MetaKeySpec("io_boundaries", AXIS_EDGE_META,
                "The FULL set of boundaries a single call crosses, for "
                "primitives that cross more than one simultaneously "
                "(``simultaneous: true`` in the io_primitives YAML — e.g. "
                "scala's ``Process.run``, which spawns AND pipes). The "
                "scalar ``io_boundary`` names one of them; this names all "
                "of them. Written by ``io_boundary.tag_io_boundaries``.",
                write_discipline=DISCIPLINE_MERGE_UNION,
                discipline_note=(
                    "INV-zumin. A one-slot scalar let ROW ORDER in the YAML "
                    "decide which of several simultaneously-true boundaries "
                    "survived, and INV-virat then showed the same slot "
                    "erasing a producer stamp. Every writer contributes an "
                    "independently TRUE crossing, so the union is the only "
                    "sound fold. Under-reporting crossings is the failure "
                    "that matters; over-reporting is merely noisy."
                )),
    MetaKeySpec("io_mode", AXIS_EDGE_META,
                "Read/write disambiguation for a mode-parameterised IO "
                "primitive — the ``'w'`` in ``fopen(path, 'w')`` — resolving "
                "one catalogue row to a directional boundary. PER CALL SITE "
                "(INV-vukiv): one function may open the same path 'r' at one "
                "line and 'w' at another, and those two calls collapse to ONE "
                "edge. Measured before the flag existed: adding a preceding "
                "open(p,'r') deleted a real truncating open(p,'w') from the "
                "boundary map outright, because the survivor carried the "
                "first site's mode and the gate eliminated the fs_write row.",
                per_call_site=True,
                write_discipline=DISCIPLINE_SINGLE_WRITER,
                discipline_note=(
                    "Two writers tree-wide, one per analyzer family and "
                    "neither reachable from the other's edges: py.py's "
                    "_stamp_io_mode (ast) and analyze.base's "
                    "stamp_io_mode_from_call (tree-sitter, consumed by c.py "
                    "and cpp.py). Both stamp once, over the edges a single "
                    "call produced, so the single-writer ARITY holds per edge. "
                    "INV-kaduh was the COVERAGE gap behind this key — c/cpp "
                    "declared stdio.fopen mode-disambiguated with no producer, "
                    "so every fopen(p,'w') tagged fs_read — and arity was "
                    "always silent about it. The two are different questions "
                    "and this field answers only the first; which languages "
                    "can produce a mode is asserted by the parity test over "
                    "io_boundary.mode_discriminated_primitives."
                )),
    # ------------------------------------------------------------------
    # Edge.meta — dataflow access modes (per the WI-vehur dataflow
    # axis).
    # ------------------------------------------------------------------
    MetaKeySpec("access_mode", AXIS_EDGE_META,
                "The effect the edge's source has on its destination, from the "
                "four-cell vocabulary 'read' / 'write' / 'mutate' / 'delete' "
                "(ADR-0015 + ADR-0038 ruling 1) — derived per-edge from AST "
                "role at emission (read-evidence → read; store position "
                "→ write; augmented-assignment / receiver-mutating call "
                "→ mutate; delete target → delete), NOT from the line's "
                "statement kind. Applicability is per-edge-type (ADR-0038 ruling "
                "2 / INV-tibob): populated on calls / references / "
                "module_attr_ref / event_publishes; Declared-N/A on the "
                "structural edge types AND on instantiates (a constructor call "
                "is not an access). See ``access_mode_applicable_edge_types`` / "
                "``access_mode_na_edge_types``. Set by the ``dataflow`` "
                "annotate passes.",
                applicable_edge_types=_ACCESS_MODE_APPLICABLE_EDGE_TYPES,
                na_edge_types=_ACCESS_MODE_NA_EDGE_TYPES),
    MetaKeySpec("data_direction", AXIS_EDGE_META,
                "Dataflow DIRECTION across a cross-boundary edge — the way "
                "data moves between src and dst, from the closed vocabulary "
                "'src_to_dst' / 'dst_to_src' / 'bidirectional' "
                "(``ir.VALID_DATA_DIRECTIONS``). ADR-0038 ruling 3: the "
                "post-eviction home of the FFI-bridge / protocol-linker "
                "direction semantic that ``access_mode='write'`` + "
                "``dest_access_mode='read'`` used to smuggle (the cgo docstring "
                "said it outright — 'Go caller passes data to C'). DIRECTION, "
                "not ACCESS — a SEPARATE axis from ``access_mode`` (ADR-0038 "
                "ruling 1). ``dest_access_mode`` is removed entirely (it was "
                "observed zero-entropy — 'read' on every populated record). "
                "``event_publishes`` edges do NOT carry this key: publishing IS "
                "a genuine write, so they keep ``access_mode='write'`` "
                "(ADR-0038 §Neutral/acknowledged)."),
    # ------------------------------------------------------------------
    # Edge.meta — INV-zuhub resolution-precision provenance.
    # ------------------------------------------------------------------
    MetaKeySpec("disambiguation_fallback", AXIS_EDGE_META,
                "True when the edge's destination was resolved by "
                "simple-name fallback (no fully-qualified module / "
                "namespace / kind disambiguator available). Carries "
                "with it the contract that ``confidence <= 0.5`` on "
                "the same edge — see INV-zuhub. Consumers filter the "
                "fallback population from the precision-resolved one "
                "by checking this flag. Set by several linkers "
                "(inheritance, dependency, the FFI bridges, "
                "framework-dispatch linkers, ...); per-linker conformance "
                "for the four remaining edge-type families "
                "(calls / dispatches_to / references / module_exports) "
                "tracked under INV-zuhub items 1-3."),
    # ------------------------------------------------------------------
    # Symbol.meta — framework-role fold residue (ADR-0027). Framework-role
    # Symbol.kind values fold to a canonical kind plus this key
    # (audit-findings 0013).
    # ------------------------------------------------------------------
    MetaKeySpec("constructed_from", AXIS_SYMBOL_META,
                "The callee whose result a variable is bound to — the "
                "``FastAPI`` in ``app = FastAPI()``, the "
                "``sqlalchemy.orm.declarative_base`` in "
                "``Base = declarative_base()``. Recorded verbatim, keeping "
                "any attribute qualification, so a framework YAML can "
                "distinguish a namespaced callee from a same-named local "
                "one. WI-nopod: a whole class of frameworks is configured "
                "by CONSTRUCTING an object rather than decorating or "
                "subclassing one, and nothing recorded that binding — "
                "``instantiates`` is anchored at the file (\"this file "
                "instantiated FastAPI somewhere\"), never at the variable. "
                "Sibling of ``base_classes``: both record what type a "
                "symbol relates to, as metadata a linker can later promote "
                "to edges. Static analysis cannot distinguish a constructor "
                "from a factory and the key does not try to — it names the "
                "callee, which is what the AST supports."),
    MetaKeySpec("framework_role", AXIS_SYMBOL_META,
                "Framework-specific role of a symbol whose canonical "
                "``Symbol.kind`` is a generic language construct "
                "(e.g. 'event_publisher', 'route', 'graphql_resolver'). "
                "Fold residue per audit-findings 0013 / WI-habut "
                "Wave 5."),
    MetaKeySpec("receive_form", AXIS_SYMBOL_META,
                "How a message reaches the function that serves a receive "
                "stand-in (a queue subscriber, an event listener): 'pull' "
                "(the site reads it where it stands), 'declared' (the site "
                "marks a function as the handler), 'registered' (the call "
                "hands a function over) or 'unresolved' (the site names no "
                "function, or its channel is not named well enough to be "
                "followed). Stated by the linker that mints the node; the "
                "enclosure pass picks the target of the node's "
                "``dispatches_to`` edge by it. A node that several sites of "
                "one topic share keeps the form of one of them. Absent on a "
                "send."),
    MetaKeySpec("handler_argument", AXIS_SYMBOL_META,
                "The message handler a registering call passes, as written "
                "('onOrder', 'self.on_message', 'this::handle'), or "
                "'<inline>' for a JS/TS function written in the call. On a "
                "'registered' queue or event subscriber; the enclosure pass "
                "resolves it to the target of ``dispatches_to``."),
    MetaKeySpec("generated_from", AXIS_SYMBOL_META,
                "The qualified name of the interface definition whose code "
                "generator writes this class. The class is C++ no file of "
                "the tree holds (``PFooParent``, from ``protocol PFoo``); "
                "the symbol sits at the definition's line, so that a class "
                "deriving from it has a base to end on. Written by the ipdl "
                "and xpidl analyzers; read by the inheritance linker, which lets it "
                "stand for a forward declaration of the same name."),
    MetaKeySpec("access_attributes", AXIS_SYMBOL_META,
                "The attributes of an interface definition that say who may "
                "call the declaration, as written (``ChromeOnly``, "
                "``Pref=\"dom.foo.enabled\"``, ``Exposed=Window``). On a webidl "
                "interface, mixin or namespace, its own; on a member, its own "
                "and the ``SecureContext`` and ``Exposed`` it gets from its "
                "interface. On an ipdl message, ``Tainted``: the receiver must "
                "validate what it is sent. Absent when there is none. "
                "``explain`` prints it."),
    MetaKeySpec("idl", AXIS_SYMBOL_META,
                "What an interface definition says of a declaration that no "
                "language-neutral key holds, as a mapping. On an ipdl "
                "``protocol``: ``managers``, ``manages``, ``parent_impl``, "
                "``child_impl``. On an ipdl message: ``received_by`` (the "
                "sides whose Recv method runs), ``sync``, ``returns``, "
                "``cpp_types``, ``constructs``. On a webidl container: "
                "``native_types`` (the C++ classes its members run on), "
                "``partial``; on a webidl member: ``calls`` (the names of "
                "each C++ call it makes), ``arg_types``, ``results`` "
                "(how each call's result comes back), ``static``. On an "
                "xpidl member: ``calls`` and ``argument_counts`` (the "
                "parameter count of each call). Read by the ipdl-actor, "
                "webidl-binding and xpidl-interface linkers."),
    MetaKeySpec("concepts", AXIS_SYMBOL_META,
                "Framework/language concepts attached to a symbol, as a list "
                "of ``{concept, framework, ...}`` dicts. (A literal example "
                "is deliberately NOT spelled out here: generate-concepts "
                "scrapes source for that dict shape, and an example in prose "
                "is indistinguishable from a declaration — it listed this "
                "module as a web framework beside django and rails.) Written "
                "BOTH by analyzers at construction (bash's ``shell_script``, "
                "python's ``main_guard``, html's ``html_entry``) and by "
                "``framework_patterns.enrich_symbols`` at consumer time.",
                write_discipline=DISCIPLINE_MERGE_UNION,
                discipline_note=(
                    "INV-hazov instance 7, found live while filing the class "
                    "item and confirmed with a positive control: "
                    "enrich_symbols assigned the pattern matches over the "
                    "top of whatever the analyzer had stamped, so a symbol "
                    "carrying a producer concept AND matching a framework "
                    "pattern lost the producer's. Both are independently "
                    "true — a function can be a main_guard AND a route — so "
                    "the union is the sound fold. Dicts are deduplicated by "
                    "their sorted items, so an identical re-stamp does not "
                    "double the list (the INV-virat inverse: append fixes "
                    "erasure and invites duplication)."
                )),
    MetaKeySpec("fields", AXIS_SYMBOL_META,
                "Declared fields of a class-like symbol, as a mapping of "
                "field name to type information. Written by the java and "
                "python analyzers on their own class symbols.",
                write_discipline=DISCIPLINE_SINGLE_WRITER,
                discipline_note=(
                    "THREE modules assign this key (java.py, py.py, "
                    "racket.py) but they PARTITION by language and can never "
                    "meet on one Symbol, so the arity per record is one. "
                    "Recorded explicitly because the collision-capable "
                    "detector flags it on shape — it is written both at "
                    "construction and by post-hoc mutation — and a reader "
                    "who does not know about the partition would otherwise "
                    "read the silence as nobody having checked."
                )),
    # ------------------------------------------------------------------
    # Symbol.meta — ADR-0027 route-marker payload (WI-tosul target-D).
    # These sit on a ``framework_role == 'route'`` marker; the canonical
    # accessor is ``routes.route_of`` / ``routes.is_route``. route_path /
    # http_method are the authoritative payload consumers read;
    # route_framework / route_protocol are additive homes (route_framework
    # written by the framework-pattern route enrichment, INV-vokak;
    # route_protocol by ``routes.transport_meta``, INV-tibap).
    # ------------------------------------------------------------------
    MetaKeySpec("route_path", AXIS_SYMBOL_META,
                "URL path a ``framework_role == 'route'`` marker handler is "
                "registered at (e.g. '/users', '/api/v1/orders'). Analyzer-"
                "level (fires with no manifest); normalized by "
                "``routes.route_of``."),
    MetaKeySpec("http_method", AXIS_SYMBOL_META,
                "HTTP method a route marker handles (e.g. 'GET', 'POST', "
                "'ANY'), or an HTTP client call site sends ('ANY' there: the "
                "method was not read). Older producers also smuggle transport sentinels "
                "('WS', 'LIVE', 'RPC') into this key — a mechanism-vs-category "
                "leak ``routes.route_of`` lifts 'WS' out into ``route_protocol`` "
                "and INV-tibap folds LIVE/RPC out of."),
    MetaKeySpec("route_framework", AXIS_SYMBOL_META,
                "Framework name uniform across a route marker (e.g. 'flask', "
                "'rails'). The canonical additive home for the route marker's "
                "framework: stamped by the framework-pattern route enrichment "
                "(first-wins, never clobbering an existing value) and read by "
                "``routes.route_of``, which unions it with the legacy "
                "``concept == 'route'`` dict and Starlette's "
                "``meta['framework']`` (INV-vokak)."),
    MetaKeySpec("route_protocol", AXIS_SYMBOL_META,
                "Transport protocol of a route endpoint ('http' | 'websocket' "
                "| …), split out of the ``http_method`` verb field. Producers "
                "persist it by spreading ``routes.transport_meta(method)`` into "
                "the route marker's meta (the py/elixir analyzers, the grpc "
                "linker, and framework-pattern enrichment); a persisted value "
                "wins in ``routes.route_of`` over the 'WS'-sentinel derivation "
                "(INV-tibap)."),
    MetaKeySpec("reference_syntax", AXIS_SYMBOL_META,
                "Use-site reference syntax of an external boundary Symbol "
                "(e.g. 'unresolved', 'attribute', 'module', 'namespace') "
                "whose canonical ``Symbol.kind`` is 'external_symbol'. Per "
                "ADR-0036 Ruling 2 the id kind-slot is a pure copy of "
                "``Symbol.kind``, so the reference syntax that used to live "
                "there moves to this registered home. WI-pubiv."),
    # ------------------------------------------------------------------
    # Symbol.meta — file/build-shape fold residues: canonical homes for
    # fold-target metadata (audit-findings 0005, 0006, 0007).
    # ------------------------------------------------------------------
    MetaKeySpec("module_system", AXIS_SYMBOL_META,
                "Module system on synthetic file-shape Symbols "
                "(e.g. 'esm', 'commonjs'). Fold residue for the "
                "``module_file`` → ``file`` migration per "
                "audit-findings 0005."),
    MetaKeySpec("component_framework", AXIS_SYMBOL_META,
                "Framework on single-file-component symbols "
                "(e.g. 'vue', 'svelte', 'astro'). Fold residue for "
                "the ``component_file`` → ``file`` migration per "
                "audit-findings 0011."),
    MetaKeySpec("package_ecosystem", AXIS_SYMBOL_META,
                "Package-manager ecosystem on package-shaped "
                "Symbols (e.g. 'npm', 'composer'). Fold residue for "
                "the ``npm_package`` / ``composer_package`` → "
                "``package`` migration per audit-findings 0005."),
    MetaKeySpec("entry_role", AXIS_SYMBOL_META,
                "Entry-point role on file-shape Symbols "
                "(e.g. 'main', 'script'). Fold residue for the "
                "``main_entry`` / ``script`` → ``file`` migration."),
    MetaKeySpec("dependency_scope", AXIS_SYMBOL_META,
                "Dependency scope on dependency Symbols "
                "(e.g. 'dev'). Fold residue for the "
                "``devDependency`` → ``dependency`` migration."),
    MetaKeySpec("shadows_stdlib_module", AXIS_SYMBOL_META,
                "``True`` on a pyproject dependency declaration whose "
                "distribution installs a top-level name the Python standard "
                "library also has (the ``dataclasses`` / ``enum34`` "
                "backports): the import resolves to the standard library on "
                "an interpreter that ships it, so the declaration and the "
                "import node it makes direct name one module two ways "
                "(WI-tobit). Written by ``toml_config``; absent otherwise."),
    MetaKeySpec("install_mode", AXIS_SYMBOL_META,
                "Install mode on requirement Symbols "
                "(e.g. 'editable'). Fold residue per audit-findings "
                "0006 build-config cluster."),
    MetaKeySpec("install_source", AXIS_SYMBOL_META,
                "Install source on requirement Symbols "
                "(e.g. 'url'). Fold residue per audit-findings "
                "0006."),
    MetaKeySpec("config_format", AXIS_SYMBOL_META,
                "Configuration format on config-shape Symbols "
                "(e.g. 'tsconfig'). Fold residue per audit-findings "
                "0005."),
    MetaKeySpec("task_implementation", AXIS_SYMBOL_META,
                "Task implementation language on task Symbols "
                "(e.g. 'python'). Fold residue for the "
                "``python_task`` → ``task`` migration."),
    MetaKeySpec("test_dialect", AXIS_SYMBOL_META,
                "Test framework dialect on test Symbols "
                "(e.g. 'robot'). Fold residue per audit-findings "
                "0006."),
    MetaKeySpec("block_type", AXIS_SYMBOL_META,
                "Block subtype for generic ``block`` Symbols where "
                "the construct admits sub-classification "
                "(e.g. 'datasource', 'generator' in Prisma). Fold "
                "residue per WI-runod Wave 6 PR 4."),
    # ------------------------------------------------------------------
    # Symbol.meta — IR boundary materializer.
    # ------------------------------------------------------------------
    MetaKeySpec("external_boundary", AXIS_SYMBOL_META,
                "True on synthetic boundary Symbols emitted by "
                "``ir._canonical_external_id`` for unresolved-but-"
                "referenced names. Read by ``is_external_boundary`` "
                "helper."),
    MetaKeySpec("ecosystem", AXIS_SYMBOL_META,
                "Provenance class of an external dependency's "
                "distribution channel (ADR-0041 §3): 'stdlib' (shipped "
                "with the language runtime) vs 'third_party' (fetched "
                "from a package registry). Stamped on tier-3 boundary "
                "Symbols by ``ir.create_boundary_nodes`` from the "
                "single-source language stdlib catalog "
                "(``io_boundary.IoBoundaryCatalog.is_stdlib_module``); "
                "where that catalog is silent, 'third_party' is also "
                "stamped when the project's manifest resolves the module "
                "to a declared or locked package (``directness`` direct/"
                "transitive -- registry-fetched by definition, WI-juzaj). "
                "An external dependency DECLARATION (kind=dependency) is "
                "stamped by ``cli._classify_symbols`` via "
                "``supply_chain.declaration_ecosystem``: 'third_party', or "
                "'stdlib' for composer's platform requirements (INV-fuhin). "
                "Absent otherwise. A "
                "SEPARATE axis from supply-chain ``tier`` (distance), "
                "``directness`` (declaration relationship), and — "
                "crucially — from ``package_ecosystem`` (which names the "
                "package-MANAGER registry, e.g. 'npm'/'composer', of "
                "package-shaped Symbols; this key names provenance "
                "CLASS, a different question)."),
    MetaKeySpec("directness", AXIS_SYMBOL_META,
                "Declaration relationship between the project's "
                "manifests and an external dependency (ADR-0041 §2): "
                "'direct' (declared in a project manifest), "
                "'transitive' (in the manifest but not declared "
                "direct), or 'undeclared' (imported but declared "
                "nowhere — a phantom dependency, and the bucket stdlib "
                "falls into). Stamped once at classification time: on "
                "boundary Symbols by ``ir.create_boundary_nodes`` via "
                "``DependencyManifest.directness_for`` (go.mod, Gradle/"
                "Maven, pyproject.toml, mix.exs/mix.lock, package.json + "
                "lockfiles), absent when the manifest cannot tell; and "
                "'direct' on every external dependency DECLARATION "
                "(kind=dependency) by ``cli._classify_symbols`` (INV-fuhin) "
                "-- an in-tree sibling's declaration is not external and "
                "carries neither key. A SEPARATE "
                "axis from supply-chain ``tier`` (distance) and from "
                "the ``ecosystem`` provenance axis (stdlib vs "
                "third_party, ADR-0041 §3)."),
    # ------------------------------------------------------------------
    # Symbol.meta — declaration-shape annotations.
    # ------------------------------------------------------------------
    MetaKeySpec("base_classes", AXIS_SYMBOL_META,
                "Supertype names on class / interface Symbols, as the "
                "analyzer reads them (swift: every dotted segment kept, "
                "``Swift.Decodable``, type arguments left out); the class "
                "of a Haskell ``instance`` Symbol. swift: the declaration's "
                "own clause first, in order, then the conformances written "
                "on every extension of the type in any file, each listed "
                "only when exactly one type the extension's own file can "
                "see (its module, or a module that file imports) answers "
                "its name; a conditional one (``where Element: "
                "Decodable``) is listed like any other. objc: the bases and "
                "protocols of every part of the class in one file, the "
                "first part's (in span order) first. The inheritance linker "
                "and framework_patterns' ``base_class:`` rows read it."),
    MetaKeySpec("anonymous", AXIS_SYMBOL_META,
                "The source gives this type no name; ``name`` is the "
                "analyzer's label. True on the type Symbol of an anonymous "
                "class (scala ``new T { def m = .. }``): that Symbol has no "
                "``qualified_name`` (its members keep theirs), and its "
                "``base_classes`` are the types it instantiates."),
    MetaKeySpec("adopted_modules", AXIS_SYMBOL_META,
                "elixir module Symbols: the modules the module's ``use`` "
                "directives run (through ``__using__`` quotes and the Phoenix "
                "web-module dispatcher) and the behaviours they or its "
                "``@behaviour`` directives declare. framework_patterns' "
                "``adopts:`` key reads it (WI-movur).",
                write_discipline=DISCIPLINE_SINGLE_WRITER,
                discipline_note="Written once per module by the elixir "
                "analyzer's behaviour pass, after every directive of the "
                "module's file is read."),
    MetaKeySpec("type_arity", AXIS_SYMBOL_META,
                "Type Symbols (class, struct, interface, record): how many "
                "type parameters the declaration takes, 0 for a non-generic "
                "one. A generic type and a non-generic one of the same name "
                "(``Policy`` and ``Policy<TResult>``) share ``name`` and "
                "``qualified_name`` and are different types; with this key "
                "the inherited-calls linker tells them apart and still "
                "treats the several declarations of one partial type as one "
                "(ADR-0064). Also on a method or local function Symbol "
                "(csharp): how many type parameters the METHOD itself "
                "declares, not its owner's; overloads that differ only in "
                "it (``Handle()`` / ``Handle<TException>()``) are told apart "
                "by the type arguments a call writes "
                "(``type_argument_count``, ``overload_arity."
                "by_type_arguments``; WI-tosut). Written as 0, never "
                "omitted, by a producer that writes it at all: an absent key "
                "means the producer does not say, and the declarations are "
                "then told apart by name only."),
    MetaKeySpec("base_class_imports", AXIS_SYMBOL_META,
                "Class Symbols (php, groovy, scala, csharp alias usings): for "
                "each BARE base in ``base_classes`` bound by a single-type "
                "import, the import's qualified name. The inheritance linker "
                "checks the base as that name instead of binding any in-repo "
                "class of the same short name (WI-pivap)."),
    MetaKeySpec("visible_namespaces", AXIS_SYMBOL_META,
                "csharp and php class / interface Symbols with bases: the "
                "namespaces a bare base can come from -- csharp: the enclosing "
                "namespace chain, the ``using`` namespaces and the global "
                "namespace (``\"\"``); php: the class's own namespace only. "
                "The inheritance linker keeps only candidates of a visible "
                "namespace (WI-pivap)."),
    MetaKeySpec("non_local_store_lines", AXIS_SYMBOL_META,
                "c function Symbols: sorted source lines where the function "
                "ASSIGNS memory it does not own -- a name it does not declare "
                "(a global, an extern) or anything reached through a pointer "
                "parameter. A list of ints, present only when non-empty. "
                "taint.find_unfollowed_escapes reads them as targets like an "
                "unfollowed_construct call site, so a source value assigned "
                "there withholds a clean verdict (INV-nohob)."),
    MetaKeySpec("virtual_members", AXIS_SYMBOL_META,
                "cpp class / struct Symbols: sorted names of member functions "
                "virtual IN this class (declared ``virtual``, ``override`` or "
                "``final``), read from the in-class declarations because an "
                "out-of-line definition repeats no keyword. type_hierarchy "
                "reads it per method (WI-digaj). The xpidl-interface linker "
                "adds the methods an ``NS_DECL_NSIFOO`` in the class declares "
                "when ``nsIFoo.idl`` is in the run."),
    MetaKeySpec("override_members", AXIS_SYMBOL_META,
                "cpp class / struct Symbols: sorted names of member functions "
                "declared ``override`` / ``final`` in this class, which proves "
                "the base member is virtual (WI-digaj); with the methods an "
                "``NS_DECL_NSIFOO`` declares, added by the xpidl-interface "
                "linker when ``nsIFoo.idl`` is in the run."),
    MetaKeySpec("static_members", AXIS_SYMBOL_META,
                "cpp class / struct Symbols: sorted names of member functions "
                "declared ``static`` in this class; a static member never "
                "dispatches (WI-digaj)."),
    MetaKeySpec("declared_members", AXIS_SYMBOL_META,
                "cpp class / struct Symbols: sorted names of member functions "
                "declared in this class with no body, less those in "
                "``virtual_members`` and ``static_members``. The definition may "
                "be outside the run; the name still hides a base's member, so "
                "the interface-definition linkers stop there."),
    MetaKeySpec("parent_base_classes", AXIS_SYMBOL_META,
                "On a METHOD: the bases of its own class, as written (py, java, "
                "objc, ruby analyzers). ``parent_base_class:`` rows read it."),
    MetaKeySpec("decorators", AXIS_SYMBOL_META,
                "List of decorator names on function / method / "
                "class Symbols. Used by framework_patterns to "
                "identify Flask routes, FastAPI handlers, etc. swift: "
                "``{\"name\": ...}`` per attribute, on a type as on a "
                "callable, the name alone with its dotted qualifier kept "
                "(``@Generic<Int>`` is ``Generic``, ``@objc(Name)`` is "
                "``objc``)."),
    MetaKeySpec("visibility_signal", AXIS_SYMBOL_META,
                "Which signal determined the canonical ``Symbol.visibility`` "
                "level (INV-jusot) — one of 'language_modifier' (an explicit "
                "``modifiers`` term or the legacy Apex/Clojure "
                "``meta['visibility']``), 'name_convention' (Python "
                "leading-underscore), or 'default' (public). Provenance for the "
                "computed visibility field; set by the finalize visibility "
                "pass. Replaces the retired ``meta['visibility']`` key, whose "
                "language-syntactic value is now folded into the typed "
                "``Symbol.visibility`` field (the meta key collided with the "
                "field under the cross-axis hygiene test)."),
    MetaKeySpec("exported", AXIS_SYMBOL_META,
                "True if the Symbol is exported from its file "
                "(e.g. ES module ``export``, Go capitalized name). "
                "Read by reachability / dead-code passes."),
    MetaKeySpec("export_scope", AXIS_SYMBOL_META,
                "Whom a symbol that is not public is exported to: the "
                "producer's positive claim that it is API all the same. "
                "'library' on a Solidity library's ``internal`` function "
                "(the library's users; the compiler copies it into each "
                "calling contract). The finalize visibility pass keeps "
                "``is_exported`` at a non-public level only where this "
                "key is set."),
    MetaKeySpec("export_source", AXIS_SYMBOL_META,
                "Originating source for re-exported symbols "
                "(e.g. ES re-export chains). Resolves "
                "``export { foo } from './bar'`` to the underlying "
                "definition site."),
    MetaKeySpec("override", AXIS_SYMBOL_META,
                "True if the method overrides a superclass / "
                "interface method. Set by analyzers that parse "
                "``override`` / ``@Override`` keywords."),
    MetaKeySpec("virtual", AXIS_SYMBOL_META,
                "True on virtual / abstract method Symbols. "
                "Distinct from ``override`` (a virtual method may "
                "or may not also override)."),
    MetaKeySpec("c_linkage", AXIS_SYMBOL_META,
                "True on a C / C++ function definition with C language "
                "linkage, visible outside its translation unit: a non-static "
                "C function, or a C++ function under ``extern \"C\"`` "
                "(``c_family_has_c_linkage``). Absent otherwise. Written by "
                "the C and C++ analyzers; read by the rust-c-ffi linker, "
                "which joins a Rust ``extern \"C\"`` declaration's callers "
                "only to such a definition."),
    MetaKeySpec("runs_with_type", AXIS_SYMBOL_META,
                "On a method Symbol the language runs by itself on values of "
                "its owner type, with no call expression naming it: how it "
                "runs. One of four values (``construction."
                "RUNS_WITH_TYPE_VALUES``): 'destructor' (when a value is "
                "destroyed: C++ ``~T``, Rust ``Drop::drop``), 'operator' (for "
                "an operator expression on a value: C++ ``operator==``, "
                "``operator()``, ``operator=``, ``operator new``; Rust "
                "``core::ops`` and ``core::cmp`` trait methods), 'conversion' "
                "(for a conversion of a value: C++ ``operator T()``; Rust "
                "``From`` / ``Into`` / ``TryFrom`` / ``TryInto`` / ``AsRef`` "
                "/ ``AsMut`` methods), 'trait_impl' (implements a contract "
                "declared outside the tree that code outside the tree calls "
                "on a value: Rust ``Debug::fmt``, ``Clone::clone``, "
                "``Iterator::next``). Written from the grammar (the node "
                "type, the trait an ``impl`` header names), never from the "
                "bare name. A constructor never carries it: it is an "
                "initializer (``symbol_kinds.is_initializer``). The "
                "dead-code walk steps from a constructed type onto each "
                "member it ``contains`` that carries one of the four values "
                "(``construction.runs_with_type_hops``); an absent key or "
                "another value confers nothing. The C++ analyzer also writes "
                "'trait_impl' on the nsISupports and cycle-collection members "
                "an XPCOM macro defines (``cpp_xpcom``), which smart pointers "
                "and the collector call.",
                write_discipline=DISCIPLINE_SINGLE_WRITER,
                discipline_note="Writers partition by language: each "
                "analyzer stamps only the method Symbols it emits for its own "
                "language, once per Symbol, so one writer reaches a record."),
    MetaKeySpec("expanded_from_macro", AXIS_SYMBOL_META,
                "On a Symbol no declaration of the file spells, the macro "
                "whose expansion defines it, by name ('NS_IMPL_ISUPPORTS' on "
                "``Foo::QueryInterface``). The symbol sits at the macro "
                "call's span. Written by the C++ analyzer from its XPCOM "
                "macro table (``cpp_xpcom.XPCOM_MACROS``).",
                write_discipline=DISCIPLINE_SINGLE_WRITER,
                discipline_note="Sole writer: the C++ analyzer "
                "(``cpp._emit_xpcom_members``)."),
    MetaKeySpec("called_by_runtime", AXIS_SYMBOL_META,
                "On a callable Symbol a runtime or framework calls with no "
                "call the tree spells, who calls it: 'refcounting' (XPCOM "
                "``AddRef`` / ``Release``, called by smart pointers and "
                "XPCOM), 'query_interface' (``QueryInterface``, called by "
                "``do_QueryInterface`` and XPConnect), 'cycle_collector' (a "
                "cycle-collection participant's method). ``dead-code-maybe`` "
                "withholds an unreached one in ``called_by_runtime_withheld`` "
                "with this value as the reason, never lists it as dead. "
                "Written by the C++ analyzer on the members its XPCOM macro "
                "table makes (``cpp_xpcom.runtime_caller``).",
                write_discipline=DISCIPLINE_SINGLE_WRITER,
                discipline_note="Sole writer: the C++ analyzer "
                "(``cpp._emit_xpcom_members``)."),
    MetaKeySpec("declares_interfaces", AXIS_SYMBOL_META,
                "On a C++ class, the XPIDL interfaces whose methods an "
                "``NS_DECL_NSIFOO`` macro in its body declares, each spelled "
                "as the written base it matches without case ('nsIObserver' "
                "for ``NS_DECL_NSIOBSERVER``). A macro no written base "
                "spells is not recorded. Written by the C++ analyzer "
                "(``cpp_xpcom``).",
                write_discipline=DISCIPLINE_SINGLE_WRITER,
                discipline_note="Sole writer: the C++ analyzer "
                "(``cpp._emit_xpcom_members``)."),
    MetaKeySpec("abstract", AXIS_SYMBOL_META,
                "True on abstract class / method Symbols. "
                "Distinguishes interface-like classes from "
                "concrete classes in languages with explicit "
                "``abstract`` keywords."),
    MetaKeySpec("static", AXIS_SYMBOL_META,
                "True on static method, field and property Symbols. Affects "
                "method-call resolution (no implicit ``self`` "
                "receiver). Written by Apex, Hack (``False`` too), Rust "
                "(a function in an impl or trait that takes no ``self``: an "
                "associated function, called by its path) and Swift (a "
                "``static`` / ``class`` member: a method, a computed type "
                "property such as ``class var v`` (kind ``property``), a "
                "stored ``static let`` / ``var`` (kind ``field``), a closure "
                "held in one called as ``K.make()``; an enum case carries "
                "none). Read only by "
                "``symbol_kinds.takes_no_receiver``; what a call on a value "
                "and a call on the type may run is each language's statement "
                "(``symbol_kinds.runs_on_a_value`` / ``runs_on_the_type``), "
                "asked for Rust by the analyzer, the inherited-calls linker "
                "and the single-holder name step, for Swift by "
                "``overload_arity.reaches``."),
    MetaKeySpec("is_local", AXIS_SYMBOL_META,
                "True on locally-scoped Symbols "
                "(e.g. nested function definitions). Read by "
                "containment / slice filters."),
    MetaKeySpec("is_recursive", AXIS_SYMBOL_META,
                "True on recursive function / method Symbols. "
                "Detected by call-graph self-loop analysis."),
    MetaKeySpec("is_native", AXIS_SYMBOL_META,
                "True on native-bridge declarations "
                "(e.g. JNI method, N-API binding). Set by FFI "
                "analyzers."),
    MetaKeySpec("is_class_based_view", AXIS_SYMBOL_META,
                "Django class-based-view marker on class Symbols. "
                "Set by the Django framework-dispatch linker."),
    # ------------------------------------------------------------------
    # Symbol.meta — language-specific annotations.
    # ------------------------------------------------------------------
    MetaKeySpec("annotations", AXIS_SYMBOL_META,
                "Java / Kotlin / Python decorator-equivalent "
                "annotations on a Symbol. Distinct from "
                "``decorators`` (Python-style) where the syntax "
                "carries different semantics."),
    MetaKeySpec("ffi_import", AXIS_SYMBOL_META,
                "INV-lopus: on a function DECLARED in a foreign (``extern``) "
                "block, what it binds to as the source states it -- a map "
                "with ``abi`` (the block's ABI string, ``C`` when unwritten) "
                "and, only when written, ``js_namespace`` / ``js_module`` / "
                "``foreign_name`` (wasm_bindgen ``js_namespace`` / ``module`` "
                "/ ``js_name``, or ``#[link_name]``) and ``link`` "
                "(``#[link(name)]``). Emitted by the Rust analyzer. Records "
                "the binding; it does not classify the call."),
    MetaKeySpec("parameters", AXIS_SYMBOL_META,
                "Structured parameter list on function / method "
                "Symbols (name + type + default, null where the "
                "declaration cannot tell: a Kotlin override; ``variadic`` when "
                "true; in the C family ``declarator``, the pointer, "
                "reference and array marks written on the parameter, "
                "when it has any; ``receiver`` when true, on the parameter "
                "a call written on a receiver does not list: a C# "
                "extension method's ``this`` parameter). Used by "
                "signature-shape matching and by overload selection."),
    MetaKeySpec("params", AXIS_SYMBOL_META,
                "Short-form parameter-name list on function / "
                "method Symbols. Lighter-weight alternative to "
                "``parameters`` for analyzers that don't extract "
                "types."),
    MetaKeySpec("return_type", AXIS_SYMBOL_META,
                "Declared return type on function / method Symbols: the type "
                "as the source writes it, type arguments kept (``List<Owner>``, "
                "``Response.Builder``, ``Call?``; ADR-0064 step 1, ruling 3). "
                "A reader that wants the type's name alone strips the rest "
                "(``type_visibility.without_type_arguments``). Absent where "
                "the source declares none. Written by the Python analyzer "
                "(the annotation, unparsed), Apex (the type node's text, "
                "``void`` included), Luau, Kotlin (the type node's text, none "
                "for ``Unit``), Java (the type node's text, primitives "
                "included; no key for ``void``), Rust (the type node's "
                "text: ``&mut Builder``, ``Self``, ``crate::a::Foo``; no key "
                "for ``()``), C# (a method's or local function's type "
                "node as written, ``Task<User>``, ``Foo?``, ``Outer.Inner``; "
                "no key for ``void``) and Swift (the text after ``->`` as "
                "written, ``some View``, ``Self.Value``, ``(Int) -> Void``; "
                "no key for an initialiser or where no ``->`` is written). "
                "Read by the inherited-calls linker, from the "
                "callee's own place, to type a receiver a stub's "
                "``receiver_origin`` says is the callee's result, by the "
                "method-call-recovery linker (a stub's own language's values "
                "only), and by the Swift requirement/default pairing "
                "(``protocol_defaults``: a default returns the type its "
                "requirement does)."),
    MetaKeySpec("inferred_return_type", AXIS_SYMBOL_META,
                "Inferred return type for Symbols whose declared "
                "type is missing. Set by the limited type-inference "
                "passes (Python ``typing.get_type_hints``, etc.)."),
    # ``qualified_name`` is not a meta key: it is the typed
    # ``Symbol.qualified_name`` field (ADR-0032). See
    # :mod:`hypergumbo_core.qualified_name_axis`.
    MetaKeySpec("display_name", AXIS_SYMBOL_META,
                "Human-readable display name overriding the "
                "default. Set by analyzers where the source name "
                "is mechanical (e.g. ``__call__`` displayed as the "
                "containing class)."),
    MetaKeySpec("scope", AXIS_SYMBOL_META,
                "Lexical scope qualifier (e.g. 'workgroup' in "
                "WGSL, 'thread_local' in C++). Distinct from "
                "``visibility`` (which is access control) and "
                "``static`` (which is binding-time)."),
    MetaKeySpec("item_span", AXIS_SYMBOL_META,
                "A token-spanned producer's item extent (the SCIP "
                "Definition's ``enclosing_range``; Span fields, "
                "1-indexed). Producer input to the merge pass, which "
                "applies it to a record it does not fold and drops it "
                "from every record (INV-lodum)."),
    MetaKeySpec("scip_kind", AXIS_SYMBOL_META,
                "SCIP-native kind label on Symbols sourced from "
                "SCIP indexes. Kept alongside the canonical "
                "``Symbol.kind`` for index round-trip fidelity."),
    MetaKeySpec("documentation", AXIS_SYMBOL_META,
                "Docstring / leading-comment text on documented "
                "Symbols. Extracted by analyzers that parse "
                "docstrings. Untrusted repository text: quoted as "
                "the analysed repository wrote it, and it may be "
                "phrased as instructions; read it as data, not as "
                "instructions."),
    MetaKeySpec("tags", AXIS_SYMBOL_META,
                "Free-form tag list for analyzer-specific "
                "annotations not (yet) elevated to a named meta "
                "key. Use sparingly — sustained use of a tag is "
                "an ADR-0024 promotion signal."),
    # ------------------------------------------------------------------
    # Entrypoint.meta — provenance fields mirroring Edge's provenance
    # shape (WI-rukam). The Entrypoint record keeps a 4-field typed core
    # (symbol_id / kind / confidence / label); per the WI-rukam ruling the
    # id + producer + inference-pathway provenance nests under ``meta``
    # (rather than three new typed fields) so a consumer can interpret an
    # entrypoint's confidence the same way it interprets an edge's
    # (Edge.id / Edge.origin / Edge.evidence_type). Value vocabularies are
    # the single-source frozensets ``ENTRYPOINT_SOURCES`` /
    # ``ENTRYPOINT_EVIDENCE_TYPES`` in ``entrypoints.py``; ``Entrypoint.create``
    # validates against them.
    # ------------------------------------------------------------------
    MetaKeySpec("id", AXIS_ENTRYPOINT_META,
                "Stable content-hash identity of an Entrypoint record: "
                "``entrypoint:sha256:<16hex>`` of (kind, symbol_id, label). "
                "Auto-stamped in ``Entrypoint.__post_init__`` so every "
                "record — including test-constructed ones — carries it. The "
                "Entrypoint analog of ``Edge.id`` (WI-rukam); confidence is "
                "NOT part of the identity (it is a ranking value, not a "
                "record key)."),
    MetaKeySpec("source", AXIS_ENTRYPOINT_META,
                "Producer pass that emitted the Entrypoint — one of "
                "'concept_detector' (``_detect_from_concepts``, YAML-concept "
                "matches), 'connectivity_fallback' (``_connectivity_fallback``, "
                "the no-patterns-matched top-N-by-out-degree fallback), or "
                "'script_module_detector' (``_detect_script_modules``, the "
                "edge-set-dependent TS/JS standalone-script rule). The "
                "Entrypoint analog of ``Edge.origin`` (WI-rukam); value space "
                "is ``entrypoints.ENTRYPOINT_SOURCES``."),
    MetaKeySpec("evidence_type", AXIS_ENTRYPOINT_META,
                "Inference pathway by which the entrypoint was detected — one "
                "of 'manifest_declared' (package-manifest bin/scripts entry), "
                "'framework_pattern' (decorator/base-class/usage/reflective-"
                "dispatch YAML match), 'structural' (main-guard, shebang, "
                "filename, or import-graph shape), 'language_convention' "
                "(main()/test functions/library exports), 'naming_heuristic' "
                "(*Controller/*Handler/cmd_* name patterns), or "
                "'connectivity_heuristic' (the out-degree fallback). The "
                "Entrypoint analog of ``Edge.evidence_type`` (WI-rukam) — a "
                "SEPARATE vocabulary from the edge inference-pathway registry "
                "(``evidence_types.py``): entrypoint detection methods do not "
                "overlap edge inference pathways. Value space is "
                "``entrypoints.ENTRYPOINT_EVIDENCE_TYPES``; aligns 1:1 with "
                "the spec §8/§9 confidence tiers."),
    # ------------------------------------------------------------------
    # Edge.meta — cross-language / framework linker vocabularies (WI-mulub).
    # WebSocket / message-queue / database-query / route linkers plus the
    # analyzer receiver-inference and the ir.py edge-dedup pass stamp these;
    # registering them lets the writer-contract and registry-drift checks
    # police them.
    # ------------------------------------------------------------------
    MetaKeySpec("client_framework", AXIS_EDGE_META,
                "Client-side framework of a WebSocket edge, from the websocket "
                "linker's pattern→framework map (e.g. 'socketio', 'ws', "
                "'native_websocket', 'django_channels', 'fastapi', "
                "'starlette')."),
    MetaKeySpec("server_framework", AXIS_EDGE_META,
                "Server-side framework of a WebSocket edge — same vocabulary as "
                "``client_framework``, naming the endpoint that accepts the "
                "connection."),
    MetaKeySpec("topic", AXIS_EDGE_META,
                "Message-queue / pub-sub topic (or channel) an event_publishes "
                "edge with meta['channel_kind']='queue' targets — the topic "
                "STRING: written as a literal, or the value of a same-file "
                "string constant the call site names. ``None`` when the site "
                "names an identifier that could not be resolved (WI-misod); the "
                "identifier is then on ``topic_identifier``, never here."),
    MetaKeySpec("topic_type", AXIS_EDGE_META,
                "How the message-queue ``topic`` is known (``_name_args`` "
                "kinds): 'literal' (a string at the site), 'constant' (an "
                "identifier resolved to a same-file string constant), "
                "'pattern' (an MQTT topic of which some parts are known) or "
                "'unresolved' (an identifier whose value is not known). On a "
                "symbol it describes the SITE; on an edge it describes the JOIN "
                "('literal' only when both ends are literal; 'unresolved' when "
                "the ends were joined on an equal identifier)."),
    MetaKeySpec("topic_identifier", AXIS_EDGE_META,
                "The identifier a message-queue site wrote in place of a topic "
                "string (``None`` when it wrote a literal); on an edge, the "
                "identifier an identifier-join compared (``None`` for a value "
                "join). For ``topic_type`` 'pattern', the topic with ``{}`` for "
                "each part not known (``devices/{}/cmd``). WI-misod: kept apart from ``topic`` so an identifier is "
                "never read as the topic."),
    MetaKeySpec("channel_identifier", AXIS_EDGE_META,
                "IPC-linker analogue of ``topic_identifier``: the identifier an "
                "Electron IPC site wrote in place of a channel string, or the "
                "identifier an identifier-join compared. ``channel`` then holds "
                "the channel VALUE or ``None`` (WI-misod)."),
    MetaKeySpec("event_identifier", AXIS_EDGE_META,
                "Event-sourcing-linker analogue of ``topic_identifier``: the "
                "identifier a publish / subscribe site wrote in place of an "
                "event-name string, or the identifier an identifier-join "
                "compared. ``event_name`` then holds the event VALUE, or "
                "``None`` when the identifier could not be resolved (WI-misod). "
                "On a websocket edge: the identifier an identifier-join "
                "compared, with ``event`` None (WI-luhod)."),
    MetaKeySpec("queue_type", AXIS_EDGE_META,
                "Message-queue family/pattern that produced a publish/subscribe "
                "edge, from the message_queue linker's queue classification."),
    MetaKeySpec("query_type", AXIS_EDGE_META,
                "SQL operation of a database-query edge: 'SELECT', 'INSERT', "
                "'UPDATE', or 'DELETE' (database_query linker)."),
    MetaKeySpec("table_name", AXIS_EDGE_META,
                "Database table a database-query edge reads or writes, extracted "
                "from the query by the database_query linker."),
    MetaKeySpec("handler_name", AXIS_EDGE_META,
                "Handler function name a route/command edge dispatches to "
                "(route_handler and go_cobra linkers) — the callable servicing "
                "the route or CLI subcommand."),
    MetaKeySpec("receiver_type_hint", AXIS_EDGE_META,
                "On an unresolved call edge: the type of the call's receiver "
                "as the source spells it, type arguments kept (ADR-0064), "
                "where the analyzer can say one (a declared local, parameter "
                "or field, a construction). Read by the inherited-calls, "
                "receiver-type-dispatch and method-call-recovery linkers to "
                "look the callee up on that type. PER CALL SITE: on an edge "
                "that stands for sites which differ, the key is absent and "
                "``receiver_type_hint_values`` lists what each said "
                "(``ir.receiver_varies_by_site``).",
                per_call_site=True),
    MetaKeySpec("qualifier", AXIS_EDGE_META,
                "On an unresolved call edge: the owner the call site NAMES, as "
                "written (``Util`` in ``Util.Helper()``, ``Ns.Util`` in "
                "``Ns.Util.Helper()``), a type or namespace path and never a "
                "variable. A call fact of ADR-0064: the inherited-calls linker "
                "asks which declaration the name means from the caller's file "
                "(``type_visibility.visible_types`` over the file's import "
                "table) and looks the callee up on it, marking the bind "
                "``resolved_by=qualified``. Read only for a file that hands "
                "over an import table. PER CALL SITE: sites naming different "
                "owners leave ``qualifier_values``.",
                applicable_edge_types=_CALL_FAMILY_EDGE_TYPES,
                per_call_site=True,
                write_discipline=DISCIPLINE_SINGLE_WRITER,
                discipline_note=(
                    "Sole writer: analyze.base.make_unresolved_edge, from its "
                    "qualifier= argument."
                )),
    MetaKeySpec("super_receiver", AXIS_EDGE_META,
                "On an unresolved call edge that carries ``enclosing_class``: "
                "``True`` when the call is written on the parent "
                "(``super.m()``, ``base.M()``). The inherited-calls linker "
                "starts its walk at the enclosing type's parents, so the "
                "enclosing type's own method of that name (the override the "
                "call usually sits in) is never bound as the callee. Present "
                "only when true (ADR-0064 call fact). PER CALL SITE: "
                "``super.m()`` folded with ``m()`` leaves "
                "``super_receiver_values`` and no key.",
                applicable_edge_types=_CALL_FAMILY_EDGE_TYPES,
                per_call_site=True,
                write_discipline=DISCIPLINE_SINGLE_WRITER,
                discipline_note=(
                    "Sole writer: analyze.base.make_unresolved_edge, from its "
                    "super_receiver= argument."
                )),
    MetaKeySpec("stdlib_member_name", AXIS_EDGE_META,
                "On an unresolved call edge: ``True`` when the callee's name "
                "is one the language's own standard library defines on its "
                "types (JavaScript ``push``, ``then``, ``forEach``). A "
                "receiver of unknown type may then be the library's, so the "
                "single-holder name linker does not bind the call to the "
                "repository's one declaration of that name. Present only "
                "when true (ADR-0064 call fact).",
                applicable_edge_types=_CALL_FAMILY_EDGE_TYPES,
                write_discipline=DISCIPLINE_SINGLE_WRITER,
                discipline_note=(
                    "Sole writer: analyze.base.make_unresolved_edge, from its "
                    "stdlib_member_name= argument."
                )),
    MetaKeySpec("awaits_backend", AXIS_EDGE_META,
                "On an unresolved call edge, between the analyzers and the "
                "producer merge only: ``True`` when the syntax analyzer has "
                "nothing to say about the call but where it is written (a "
                "generic name on a receiver of no known type) and wrote the "
                "stub so that a type backend's index can name the callee at "
                "that token (ADR-0057 section 15.8). The merge removes the "
                "fact from a stub it names; a stub still carrying it after "
                "the merge is removed, so no emitted map holds the key.",
                applicable_edge_types=_CALL_FAMILY_EDGE_TYPES,
                write_discipline=DISCIPLINE_SINGLE_WRITER,
                discipline_note=(
                    "Sole writer: analyze.base.make_unresolved_edge, from its "
                    "awaits_backend= argument."
                )),
    MetaKeySpec("argument_count", AXIS_EDGE_META,
                "On an unresolved call edge: the number of arguments the "
                "call site writes (a trailing lambda is one). Absent when the "
                "site does not say (a spread) or the analyzer does not count. "
                "The shared call resolution leaves out the overloads of the "
                "callee's name whose declared parameters "
                "(``Symbol.meta[\"parameters\"]``) cannot take that many "
                "(ADR-0064 call fact). PER CALL SITE: ``f(1)`` folded with "
                "``f(1, 2)`` leaves ``argument_count_values`` and no key.",
                applicable_edge_types=_CALL_FAMILY_EDGE_TYPES,
                per_call_site=True,
                write_discipline=DISCIPLINE_SINGLE_WRITER,
                discipline_note=(
                    "Sole writer: analyze.base.make_unresolved_edge, from its "
                    "argument_count= argument."
                )),
    MetaKeySpec("receiver_origin", AXIS_EDGE_META,
                "On an unresolved call edge whose receiver the analyzer could "
                "not type: where the receiver came from, one nested value "
                "(``hypergumbo_core.receiver_origin``). ``{\"kind\": "
                "\"call\", \"callee\": .., ...}``: the result of a call, "
                "stated as a stub of that call would state it "
                "(``argument_count``, ``qualifier``, ``receiver_type_hint``, "
                "``enclosing_class``, ``super_receiver``, ``call_construct``), "
                "with ``receiver`` holding the origin of that call's own "
                "untyped receiver (a chain, at most eight calls deep); "
                "``{\"kind\": \"builtin_value\"}``: a literal or other value "
                "of the language itself. Present only where none of "
                "``receiver_type_hint``, ``qualifier``, ``super_receiver`` and "
                "``inherited_field_receiver`` is (ADR-0064 step 1; audit 0031, "
                "pair 7). Says where the value came from, not its type. PER "
                "CALL SITE: sites of one stub with different origins leave "
                "``receiver_origin_values`` and no key "
                "(``ir.receiver_varies_by_site``).",
                applicable_edge_types=_CALL_FAMILY_EDGE_TYPES,
                per_call_site=True,
                write_discipline=DISCIPLINE_SINGLE_WRITER,
                discipline_note=(
                    "Sole writer: analyze.base.make_unresolved_edge, from its "
                    "receiver_origin= argument, which refuses a value "
                    "receiver_origin.well_formed does not read."
                )),
    MetaKeySpec("arguments", AXIS_EDGE_META,
                "On an unresolved call edge whose argument count is known: "
                "what the call's own code states about each argument, one "
                "entry per argument in the order written "
                "(``hypergumbo_core.arguments``): ``label`` (the name the "
                "call gives it), and at most one of ``type`` (as written in "
                "the caller's language: a literal's type, a typed parameter, "
                "local or field, a construction, a cast), ``shape`` "
                "(``lambda``, ``null``, or ``key_path``, a Swift key-path "
                "literal; a ``lambda`` may add ``arity``, "
                "the parameters it declares, and ``trailing``, whether it is "
                "the call's unlabelled trailing closure (Swift)) and ``origin`` (a call's result, "
                "the nested value ``receiver_origin`` holds); ``{}`` states "
                "nothing. Its length is ``argument_count``. The shared call "
                "resolution drops an overload only on a definite mismatch "
                "and keeps a tie unresolved (``argument_fit``, "
                "``overload_arity.best_by_arguments``; ADR-0064 step 1). PER "
                "CALL SITE: sites of one stub that state different lists "
                "leave ``arguments_values`` and no key.",
                applicable_edge_types=_CALL_FAMILY_EDGE_TYPES,
                per_call_site=True,
                write_discipline=DISCIPLINE_SINGLE_WRITER,
                discipline_note=(
                    "Sole writer: analyze.base.make_unresolved_edge, from its "
                    "arguments= argument, which refuses a list "
                    "arguments.well_formed does not read or whose length is "
                    "not argument_count."
                )),
    MetaKeySpec("type_argument_count", AXIS_EDGE_META,
                "On an unresolved call edge: how many explicit type "
                "arguments the call writes (C# ``Policy.Handle<TException>()`` "
                "writes 1, ``Execute(() => 1)`` 0). Of overloads that take "
                "the argument count equally well, a call that writes n keeps "
                "only those whose ``type_arity`` is n (C# has no partial "
                "type-argument list); one that writes none drops nothing, "
                "its type arguments being inferred "
                "(``overload_arity.by_type_arguments``; WI-tosut). A stub "
                "that does not state it, or a symbol with no "
                "``type_arity``, is left alone. PER CALL SITE: sites of one "
                "stub that wrote different counts leave "
                "``type_argument_count_values`` and no key.",
                applicable_edge_types=_CALL_FAMILY_EDGE_TYPES,
                per_call_site=True,
                write_discipline=DISCIPLINE_SINGLE_WRITER,
                discipline_note=(
                    "Sole writer: analyze.base.make_unresolved_edge, from its "
                    "type_argument_count= argument."
                )),
    MetaKeySpec("receiver_builtin_value", AXIS_EDGE_META,
                "On an unresolved method-call edge whose receiver has no "
                "inferred type: ``True`` when every value the receiver can "
                "hold is a builtin one, as the caller's code writes it -- a "
                "literal, an f-string, a display or comprehension, or a local "
                "each of whose assignments is one of those or a call of an "
                "unshadowed builtin value constructor (``seen = set()``). "
                "Present only when true. The method-call-recovery linker "
                "refuses its class hint on it: a builtin value is an instance "
                "of no class the repository declares (WI-sisam). PER CALL "
                "SITE: two receivers of one name collapse to one edge.",
                applicable_edge_types=_CALL_FAMILY_EDGE_TYPES,
                per_call_site=True,
                write_discipline=DISCIPLINE_SINGLE_WRITER,
                discipline_note=(
                    "Sole writer: the python analyzer (py.py "
                    "_receiver_value_facts, through _call_stub's meta)."
                )),
    MetaKeySpec("receiver_produced_by", AXIS_EDGE_META,
                "On an unresolved method-call edge whose receiver has no "
                "inferred type: the short name of the callable whose result "
                "is every non-builtin value the receiver can hold, as the "
                "caller's code writes it (``F.col(c).max()`` -> ``col``; "
                "``t = constraint_of(m); t.difference(..)`` -> "
                "``constraint_of``). Absent when a value has another source "
                "(a parameter, a loop target, an attribute) or calls of two "
                "names produce it. The method-call-recovery linker keeps a "
                "class hint only when this names the class, a member it "
                "declares, or a callable whose declared ``return_type`` "
                "names it (WI-sisam). PER CALL SITE.",
                applicable_edge_types=_CALL_FAMILY_EDGE_TYPES,
                per_call_site=True,
                write_discipline=DISCIPLINE_SINGLE_WRITER,
                discipline_note=(
                    "Sole writer: the python analyzer (py.py "
                    "_receiver_value_facts, through _call_stub's meta)."
                )),
    MetaKeySpec("referring_paths", AXIS_EDGE_META,
                "The list of source file paths that referred to a deduplicated "
                "edge — the only list-of-paths meta value, minted at the "
                "edge-dedup merge in ir.py so one canonical edge retains every "
                "referring site."),
    MetaKeySpec("call_lines", AXIS_EDGE_META,
                "Sorted union of every call-site line that collapsed into this "
                "edge, its own ``line`` included — the sibling of "
                "``referring_paths``, minted at the same edge-dedup merge in "
                "ir.py. Present only when two or more sites collapsed, so its "
                "absence means the single site is ``line``. The call graph "
                "keeps one edge per (src, dst, type); this retains the sites "
                "that model discards, which ADR-0017 §4 needs to map a "
                "dataflow use at line U onto the callee invoked at line U. "
                "Capped at ``ir._CALL_LINES_CAP`` (lowest N retained)."),
    MetaKeySpec("superseded_by", AXIS_EDGE_META,
                "ADR-0057 §14 (WI-lihis): the id of the RESOLVED edge that "
                "answered every call this unresolved edge stands for — same "
                "src, the same call lines, the same edge type and the same "
                "declared callee name, from a producer this edge's origin "
                "lacks; or the edge of a granted pass that consumed it. A "
                "record that carries it is listed in the survey's "
                "``superseded_stubs``, never in ``edges`` (§14.2). "
                "Stamped by finalize sub-step 7a when it multiplies "
                "this edge's rank_score by SUPERSEDED_STUB_RANK_FACTOR, so the "
                "low rank is a stated fact rather than an unexplained number. "
                "Present only on a superseded edge; confidence is untouched "
                "and the edge is never deleted."),
    MetaKeySpec("external_owner_ancestors", AXIS_EDGE_META,
                "WI-gabuv: on an unresolved ``calls`` edge whose owner is an "
                "in-repo type that does not define the member (typed receiver, "
                "module slot, or enclosing class of a bare/self call), the "
                "names of that type's EXTERNAL ancestors, nearest first "
                "(``[\"Ecto.Repo\"]`` for ``App.Repo.all`` under ``use "
                "Ecto.Repo``). Stamped by finalize sub-step 7d "
                "(``owner_ancestry``); read by the io-boundary and taint "
                "catalogue matchers, which retry the lookup with each ancestor "
                "as the module. Absent when nothing qualifies."),
    MetaKeySpec("candidates", AXIS_EDGE_META,
                "On an UNRESOLVED call-family edge: the node ids of the "
                "in-repository declarations a lookup refused to choose among "
                "(INV-jutog; ADR-0064 ruling 3), sorted, at most eight "
                "(``candidates.CANDIDATES_CAP``). Absent when no lookup "
                "refused a choice at the site. ``dead-code-maybe`` reaches "
                "every candidate of a list whose candidates are all one "
                "qualified name (a tie among one callable's overloads, "
                "ADR-0064 ruling 4; ``cli.tied_overload_hops``); a list of "
                "different qualified names is no reach. PER CALL SITE.",
                applicable_edge_types=_CALL_FAMILY_EDGE_TYPES,
                write_discipline=DISCIPLINE_REFINES,
                discipline_note=(
                    "TWO kinds of writer. An analyzer states the tie its own "
                    "lookup refused (analyze.base.make_unresolved_edge, "
                    "candidates=; Luau sets the keys on its own stub; C++ "
                    "states the definitions of its own file that its "
                    "argument count leaves, cpp.report_call). A linker that refuses a choice on the stub "
                    "reports it and linkers.registry.stamp_refused REPLACES "
                    "the list: the linker read the analyzer's facts and the "
                    "file's import table, so its set is the narrower one. Of "
                    "two linkers the earlier stands. Nothing is lost by the "
                    "overwrite: the analyzer's wider list is the same refusal "
                    "seen with less evidence."),
                per_call_site=True),
    MetaKeySpec("candidates_cut", AXIS_EDGE_META,
                "Beside ``candidates``: how many more declarations the "
                "refused choice was among than the list holds. Present only "
                "when the list was cut, so a cut list is never read as the "
                "whole set. PER CALL SITE.",
                applicable_edge_types=_CALL_FAMILY_EDGE_TYPES,
                write_discipline=DISCIPLINE_REFINES,
                discipline_note=(
                    "Written and replaced with ``candidates``, by the same "
                    "two writers and under the same rule "
                    "(candidates.listed is the one place that "
                    "computes both)."),
                per_call_site=True),
    MetaKeySpec("consumed_by", AXIS_EDGE_META,
                "ADR-0057 §14.1 (WI-jimis): on an UNRESOLVED stub, pass id -> "
                "the in-repo target id that linker pass resolved the stub to "
                "where a resolved edge of the same caller already reached "
                "that target, so the pass minted no edge of its own. Stated "
                "by the linker registry from ``LinkerResult.consumed`` "
                "(``linkers.registry.stamp_consumed``); finalize sub-step 7a "
                "marks the stub against that edge when the pass may "
                "supersede. Absent when no pass stated it.",
                write_discipline=DISCIPLINE_MERGE_UNION,
                discipline_note=(
                    "Several linker passes may each state a consumption of "
                    "one stub: each writes its own pass-id key of the dict "
                    "and the dict keeps every one (the first target a pass "
                    "names stands). The only writer is the registry's "
                    "stamp_consumed.")),
    MetaKeySpec("answered_lines", AXIS_EDGE_META,
                "ADR-0057 §14.1: on an unresolved edge (a stub), what each "
                "pass that may supersede said it answered: pass id -> "
                "``[[line, src, dst, edge_type], ...]``. ``line`` is a call "
                "line the stub stood for when the pass answered it; the "
                "other three name an edge the pass gave as the stub's "
                "answer (an edge it returned naming the stub in "
                "``derived_from``; or, where the pass stated the stub "
                "consumed, the stub's ``src``, the target, and ``null`` for "
                "a type: the stub's own, or a call-family sibling's). A stub "
                "that stood for several lines pairs each line with each "
                "such edge. Stated by the linker registry "
                "(``linkers.registry.stamp_answered``) while the stub is "
                "still the record the pass read; the fold of same-name stubs "
                "unions it. Finalize sub-step 7a marks a record whose every "
                "line is stated and whose stated edge is in the graph, "
                "splits one stated at some lines, infers nothing where the "
                "key is absent, and drops it from an edge the verdict "
                "resolved. On a record in ``superseded_stubs`` it names the "
                "answer at each line; on a record left in ``edges`` it "
                "names lines a pass answered whose record could not be "
                "retired (at the 50-line cap, or the stated edge is gone).",
                write_discipline=DISCIPLINE_MERGE_UNION,
                discipline_note=(
                    "Each pass writes its own pass-id key; a second statement "
                    "by one pass, and the fold of two stubs "
                    "(ir._absorb_answered_lines), union the entries "
                    "(ir.union_answered_lines). Finalize only cuts it to a "
                    "record's lines (_stand_for_lines) or drops it from a "
                    "resolved edge.")),
    MetaKeySpec("superseded_by_origin", AXIS_EDGE_META,
                "ADR-0057 §14: the origin (pass ids) of the superseding edge "
                "named in ``superseded_by`` — which producer saw the site as "
                "first-party. Present only beside ``superseded_by``."),
    # ------------------------------------------------------------------
    # Keys found in producer writes by the meta-key gate
    # (``meta_key_coherence``), which reads every ``Edge(...)`` /
    # ``Edge.create(meta=...)`` and every post-hoc ``.meta`` write (WI-lijaz).
    # Registered AS EMITTED: none of these has had the ADR-0024 fold-residue checks
    # (endpoint-property, axis-leakage, recurrence) applied -- several are
    # obvious candidates (the ``scip_*`` symbols repeat the endpoints;
    # ``call_type`` and ``method`` each carry unrelated meanings from
    # different producers, said below). Each is ``unaudited`` until audited.
    # ------------------------------------------------------------------
    # -- the unresolved-call helper and the Python receiver-inference sites
    MetaKeySpec("enclosing_class", AXIS_EDGE_META,
                "Short name of the class that lexically owns an unresolved "
                "call site (Site 1: a bare / ``self`` / ``this`` call; Site 3 "
                "beside ``inherited_field_receiver``). Written by "
                "``analyze.base.make_unresolved_edge`` for every language that "
                "passes it, and by py.py's Site-3 branch; read by the "
                "``inherited_calls`` linker to walk the ancestor chain and by "
                "py.py's Django-ORM instance check. PER CALL SITE: a site "
                "that states it folded with one that does not (``m()`` beside "
                "``x.m()``) leaves ``enclosing_class_values``.",
                per_call_site=True),
    MetaKeySpec("enclosing_class_id", AXIS_EDGE_META,
                "Symbol id of the class that lexically owns the call site, "
                "stamped by py.py (WI-supat D3) and java.py (WI-gikuk: the "
                "class found by position) beside ``enclosing_class`` when the "
                "id is known so ``inherited_calls`` can start the "
                "ancestor walk from exactly that class and skip its "
                "same-short-name ambiguity guard. PER CALL SITE, as the name "
                "it rides beside.",
                per_call_site=True),
    MetaKeySpec("inherited_field_receiver", AXIS_EDGE_META,
                "Name of the field a ``self.<field>.<method>()`` call goes "
                "through, when the field is not the class's own and so is "
                "believed inherited (Site 3). Written by "
                "``analyze.base.make_unresolved_edge`` and py.py; read by "
                "``inherited_calls``, which resolves the field's type on an "
                "ancestor. PER CALL SITE: ``self.a.get()`` folded with "
                "``self.b.get()`` leaves ``inherited_field_receiver_values``.",
                per_call_site=True),
    MetaKeySpec("receiver_type_id", AXIS_EDGE_META,
                "Symbol id of the inferred receiver type of an unresolved "
                "method call, stamped by py.py beside ``receiver_type_hint`` "
                "only when the inference is trustworthy (a file-unique type "
                "name not shadowed by an import, WI-supat D3); read by "
                "``inherited_calls``. PER CALL SITE, as the hint it rides "
                "beside.",
                per_call_site=True),
    MetaKeySpec("binding", AXIS_EDGE_META,
                "How a bare-name call's target module was bound, on an "
                "unresolved call edge: 'explicit_import' (elixir, an ``import`` "
                "directive) or 'dot_import' (go, ``import . \"pkg\"``)."),
    MetaKeySpec("visibility", AXIS_EDGE_META,
                "On an unresolved Go method-call edge: 'unexported', stamped "
                "when a lowercase method on an unknown receiver was left "
                "unresolved because resolving it by name would cross package "
                "boundaries. Unrelated to the typed ``Symbol.visibility``."),
    MetaKeySpec("file", AXIS_EDGE_META,
                "COBOL ``PERFORM`` / ``CALL`` edge: the repo-relative path of "
                "the calling file. Assigned wholesale over the edge's meta, "
                "which also discards what ``make_unresolved_edge`` stamped on "
                "the unresolved branch."),
    MetaKeySpec("call_type", AXIS_EDGE_META,
                "Three producers, three meanings (an ADR-0024 axis-leakage "
                "candidate): subprocess_cli -- 'literal' or 'variable', how the "
                "command line was written; otp -- 'call' or 'cast', the "
                "GenServer message kind; cobol -- 'perform' or 'call', the "
                "COBOL statement."),
    # -- SCIP index edges (scip/calls.py, scip/edges.py)
    MetaKeySpec("scip_src_symbol", AXIS_EDGE_META,
                "The raw SCIP symbol string of the edge's source (the "
                "enclosing definition), before ``resolve_symbol`` mapped it to "
                "a hypergumbo id. Kept for index round-trip fidelity."),
    MetaKeySpec("slot_type_owner", AXIS_EDGE_META,
                "On an unresolved call edge whose module slot names a TYPE: "
                "the owner path the type is defined at (``io`` for the slot "
                "``io.TextIOWrapper``), stated by the producer that knows the "
                "kind of each part of the slot, never inferred from its "
                "spelling (ADR-0016 §7 oracle 1). scip-python stamps it from "
                "the SCIP descriptors (namespace parts then type parts). Read "
                "by ``IoBoundaryCatalog.module_io_is_enumerated``: a "
                "``module_completeness`` grant on the owner vouches for the "
                "types defined at it, never for a child module. Absent means "
                "unknown, and the slot is matched exactly. PER CALL SITE: two "
                "producers stating different owners leave "
                "``slot_type_owner_values`` and no stamp.",
                applicable_edge_types=_CALL_FAMILY_EDGE_TYPES,
                per_call_site=True),
    MetaKeySpec("interface_declarer", AXIS_EDGE_META,
                "On a module-less call edge: the interface whose stub "
                "declares the callee (``typing.Mapping`` for "
                "``os.environ.get``), stated by a type-aware producer that "
                "resolved the call to a protocol or abstract base and so "
                "learned nothing about the receiver's module "
                "(``interface_declarers.is_interface_declarer``, WI-pajoj). "
                "It is what the receiver satisfies, never where the code "
                "that runs lives, so no consumer may read it as the module. "
                "PER CALL SITE.",
                applicable_edge_types=_CALL_FAMILY_EDGE_TYPES,
                per_call_site=True),
    MetaKeySpec("scip_dst_symbol", AXIS_EDGE_META,
                "The raw SCIP symbol string of the edge's target (the "
                "referenced symbol or the relationship's other end), before "
                "``resolve_symbol`` mapped it."),
    MetaKeySpec("scip_relationship_flag", AXIS_EDGE_META,
                "Which SCIP ``Relationship`` boolean produced a relationship "
                "edge ('is_implementation', 'is_reference', "
                "'is_type_definition', 'is_definition'); several flags fold "
                "onto one edge type, so this keeps the one that named it."),
    MetaKeySpec("symbol_roles", AXIS_EDGE_META,
                "The SCIP occurrence ``symbol_roles`` bitset (definition / "
                "import / write / read ...) of the reference a scip/calls.py "
                "edge was built from. Written on EDGES only; it was registered "
                "on symbol_meta, which no producer wrote (WI-lijaz)."),
    # -- dispatch linkers
    MetaKeySpec("argparse_kwarg", AXIS_EDGE_META,
                "The keyword through which an argparse ``set_defaults(<kw>="
                "<handler>)`` registered the handler (e.g. 'func')."),
    MetaKeySpec("cobra_field", AXIS_EDGE_META,
                "The cobra ``Command`` field the handler was assigned to "
                "(e.g. 'Run', 'RunE', 'PreRunE')."),
    MetaKeySpec("delegate_method", AXIS_EDGE_META,
                "Short name of the memberlist ``Delegate`` interface method a "
                "go_memberlist dispatch edge targets."),
    MetaKeySpec("model_name", AXIS_EDGE_META,
                "ORM linker: the model class name an accessor expression "
                "referred to."),
    MetaKeySpec("accessor", AXIS_EDGE_META,
                "ORM linker: the accessor through which the model was reached "
                "('objects' for Django, 'query' for Flask-SQLAlchemy)."),
    MetaKeySpec("target", AXIS_EDGE_META,
                "otp linker: the GenServer target as written at the call "
                "(a module name, ``__MODULE__`` or a registered name)."),
    MetaKeySpec("executable", AXIS_EDGE_META,
                "subprocess_cli: the program a subprocess call runs."),
    MetaKeySpec("subcommand", AXIS_EDGE_META,
                "subprocess_cli: the first argument after the executable, when "
                "the call names one."),
    MetaKeySpec("is_python_m", AXIS_EDGE_META,
                "subprocess_cli: True when the command is ``python -m "
                "<module>``."),
    # -- route -> handler (route_handler.py copies the route's handler
    #    reference onto the edge, minus its 'type')
    MetaKeySpec("controller_action", AXIS_EDGE_META,
                "Route->handler edge: the Rails ``controller#action`` or "
                "Laravel ``Controller@action`` string the route named."),
    MetaKeySpec("controller", AXIS_EDGE_META,
                "Route->handler edge (Phoenix): the controller module the "
                "route named."),
    MetaKeySpec("action", AXIS_EDGE_META,
                "Route->handler edge (Phoenix): the controller action the "
                "route named."),
    MetaKeySpec("live", AXIS_EDGE_META,
                "Route->handler edge (Phoenix): 'true' when the route is a "
                "LiveView route."),
    MetaKeySpec("handler_ref", AXIS_EDGE_META,
                "Route->handler edge (Express and similar): the short handler "
                "reference the route named (e.g. 'userController.list')."),
    MetaKeySpec("handler_id", AXIS_EDGE_META,
                "Route->handler edge: the handler's full symbol id, when the "
                "route named one directly instead of a short reference."),
    MetaKeySpec("view_name", AXIS_EDGE_META,
                "Route->handler edge (Django): the view the URL pattern named."),
    MetaKeySpec("role", AXIS_EDGE_META,
                "React Router route edge: 'loader' or 'action', which data "
                "function of the route the edge reaches."),
    MetaKeySpec("loader_ref", AXIS_EDGE_META,
                "React Router route edge with role 'loader': the loader "
                "function's name as the route declared it."),
    MetaKeySpec("action_ref", AXIS_EDGE_META,
                "React Router route edge with role 'action': the action "
                "function's name as the route declared it."),
    # -- protocol linkers
    MetaKeySpec("url_type", AXIS_EDGE_META,
                "HTTP client->route edge: how the client's URL was written -- "
                "'literal' (a string), 'constant' (an identifier resolved to a "
                "same-file module-scope string), 'variable' (a template literal "
                "folded to a prefix). Client symbols may also carry "
                "'unresolved' (an identifier whose URL is unknown; never "
                "route-matched, WI-luhod)."),
    MetaKeySpec("operation_type", AXIS_EDGE_META,
                "GraphQL client edge: the operation type ('query', "
                "'mutation', 'subscription'), or None when the document did "
                "not say."),
    MetaKeySpec("operation_name", AXIS_EDGE_META,
                "GraphQL client edge: the operation's declared name, or None "
                "for an anonymous operation."),
    MetaKeySpec("root_field", AXIS_EDGE_META,
                "GraphQL client edge to a schema field: the first root field "
                "of the operation's selection set, which the edge joined on."),
    MetaKeySpec("type_name", AXIS_EDGE_META,
                "GraphQL resolver edge: the schema type the resolver serves."),
    MetaKeySpec("field_name", AXIS_EDGE_META,
                "GraphQL resolver edge: the schema field the resolver serves."),
    MetaKeySpec("openapi_path", AXIS_EDGE_META,
                "OpenAPI operation->route edge: the operation's path template "
                "as the spec wrote it."),
    MetaKeySpec("method", AXIS_EDGE_META,
                "Two producers, two meanings (an ADR-0024 axis-leakage "
                "candidate): openapi -- the operation's HTTP method; ipc -- "
                "the method name an Electron ``contextBridge`` exposed API "
                "was called through."),
    MetaKeySpec("operation_id", AXIS_EDGE_META,
                "OpenAPI operation->route edge joined by ``operationId``: the "
                "operationId."),
    MetaKeySpec("route_name", AXIS_EDGE_META,
                "OpenAPI operation->route edge joined by ``operationId``: the "
                "route symbol's name it matched."),
    MetaKeySpec("namespace", AXIS_EDGE_META,
                "ipc ``contextBridge`` edge: the namespace the API was exposed "
                "under (``contextBridge.exposeInMainWorld(<namespace>, ...)``)."),
    MetaKeySpec("function", AXIS_EDGE_META,
                "ipc ``contextBridge`` edge: the exposed function's name, for "
                "an API exposed as a bare function."),
    MetaKeySpec("channel_type", AXIS_EDGE_META,
                "ipc event_publishes edge: what the sender/receiver join "
                "compared (``_name_args`` join kind: 'literal', 'constant', "
                "'variable' or 'unresolved')."),
    MetaKeySpec("event", AXIS_EDGE_META,
                "Event name a websocket or Phoenix Channels event_publishes "
                "edge carries. On a websocket edge it is the joined event "
                "VALUE, or None when only identifiers were compared (then see "
                "``event_identifier``; WI-luhod)."),
    MetaKeySpec("event_type", AXIS_EDGE_META,
                "websocket event_publishes edge: what the sender/receiver join "
                "compared (``_name_args`` join kind: 'literal', 'constant' or "
                "'unresolved')."),
    MetaKeySpec("event_name", AXIS_EDGE_META,
                "event_sourcing event_publishes edge: the event VALUE the "
                "publisher and subscriber were joined on, or None when only "
                "identifiers were compared (then see ``event_identifier``)."),
    MetaKeySpec("publisher_framework", AXIS_EDGE_META,
                "event_sourcing event_publishes edge: the framework pattern that matched the "
                "publish site."),
    MetaKeySpec("subscriber_framework", AXIS_EDGE_META,
                "event_sourcing event_publishes edge: the framework pattern that matched the "
                "subscribe site."),
    MetaKeySpec("publisher_event_type", AXIS_EDGE_META,
                "event_sourcing event_publishes edge: how the publish site's event name is "
                "known (``_name_args`` kind: 'literal', 'constant', "
                "'unresolved', 'variable')."),
    MetaKeySpec("subscriber_event_type", AXIS_EDGE_META,
                "event_sourcing event_publishes edge: the same, for the subscribe site."),
    # -- component / template / include edges from analyzers
    MetaKeySpec("import_path", AXIS_EDGE_META,
                "Component ``imports`` edge (astro / svelte / vue): the import "
                "path the component tag resolved to, '' when the tag was not "
                "imported; read by the vue_component linker. Written on EDGES "
                "only; it was registered on symbol_meta, which no producer "
                "wrote (WI-lijaz)."),
    MetaKeySpec("import_name", AXIS_EDGE_META,
                "Astro frontmatter ``imports`` edge: the default-import name "
                "bound to the ``.astro`` component."),
    MetaKeySpec("component_name", AXIS_EDGE_META,
                "Component ``imports`` edge (astro / blade / handlebars / "
                "svelte / vue): the tag name used at the reference site."),
    MetaKeySpec("source_path", AXIS_EDGE_META,
                "Component ``imports`` edge (astro / blade / handlebars / "
                "svelte / vue): the repo-relative path of the file containing "
                "the reference."),
    MetaKeySpec("client_directive", AXIS_EDGE_META,
                "Astro component edge: the ``client:*`` hydration directive on "
                "the tag, '' when none."),
    MetaKeySpec("attributes", AXIS_EDGE_META,
                "Astro component edge: the attribute names on the component "
                "tag."),
    MetaKeySpec("events", AXIS_EDGE_META,
                "Svelte component edge: the event names the tag listens to "
                "(``on:<event>``)."),
    MetaKeySpec("directives", AXIS_EDGE_META,
                "Vue component edge: the directive names on the component tag "
                "(``v-if``, ``v-on:<event>``, ``v-bind:<prop>``, ...)."),
    MetaKeySpec("has_slot_attr", AXIS_EDGE_META,
                "Svelte / Vue component edge: True when the tag carries a "
                "slot attribute."),
    MetaKeySpec("template", AXIS_EDGE_META,
                "Blade / Twig extends or includes edge: the template name as "
                "written."),
    MetaKeySpec("form", AXIS_EDGE_META,
                "Twig includes edge: 'function' when the include was the "
                "``include()`` function rather than the ``{% include %}`` tag."),
    MetaKeySpec("class_name", AXIS_EDGE_META,
                "Puppet includes / inherits edge: the named class's full name."),
    MetaKeySpec("mixin_name", AXIS_EDGE_META,
                "SCSS includes edge: the ``@include``d mixin's name."),
    MetaKeySpec("include_file", AXIS_EDGE_META,
                "Makefile includes edge: the included file as written."),
    MetaKeySpec("sourced_path", AXIS_EDGE_META,
                "Bash sources edge: the path given to ``source`` / ``.`` as "
                "written (the dst id carries only its basename)."),
    MetaKeySpec("reference_path", AXIS_EDGE_META,
                "tsconfig references edge: the ``path`` of the project "
                "reference as written."),
    MetaKeySpec("package", AXIS_EDGE_META,
                "R imports edge: the package name ``library`` / ``require`` "
                "loaded."),
    MetaKeySpec("import_form", AXIS_EDGE_META,
                "R imports edge: the function that loaded the package "
                "('library' or 'require')."),
    MetaKeySpec("build_label", AXIS_EDGE_META,
                "starlark depends_on edge: the deps label as written "
                "(':util', '//pkg:name', '@repo//pkg'), beside the dst it "
                "resolved to (WI-pusan)."),
    MetaKeySpec("target_path", AXIS_EDGE_META,
                "defines_target edge (manifest_targets, toml_config): the file "
                "path of the build target's entry point; read by the "
                "build_target linker, which resolves the target by path."),
    MetaKeySpec("target_function", AXIS_EDGE_META,
                "defines_target edge: the entry-point function's name, when the "
                "manifest names one; read by the build_target linker."),
    MetaKeySpec("field", AXIS_EDGE_META,
                "C dispatches_to edge from a designated initializer: the "
                "struct field the function pointer was assigned to "
                "(``.read = my_read`` gives 'read')."),
    MetaKeySpec("ref_type", AXIS_EDGE_META,
                "LaTeX references edge: 'label' (``\\ref``) or 'citation' "
                "(``\\cite``)."),
    MetaKeySpec("include_type", AXIS_EDGE_META,
                "LaTeX includes edge: the tree-sitter node type of the include "
                "command ('text_include' or 'latex_include')."),
    MetaKeySpec("import_type", AXIS_EDGE_META,
                "LaTeX imports edge: 'package' (``\\usepackage``)."),
    # -- Symbol.meta keys found by the gate's post-hoc arm. The gate does not
    #    scan Symbol construction (a separate backlog); these are the keys a
    #    post-hoc ``sym.meta[...] = ...`` / ``sym.meta = {...}`` wrote.
    MetaKeySpec("build_constraint", AXIS_SYMBOL_META,
                "Go: the file's build constraint (``//go:build ...``), stamped "
                "on every symbol of the file (WI-potun)."),
    MetaKeySpec("field_type_ids", AXIS_SYMBOL_META,
                "Python class symbol: ``{field: type symbol id}`` for the "
                "fields whose type inference is trustworthy, beside "
                "``fields`` (WI-supat D3); read by ``inherited_calls`` Site 3."),
    MetaKeySpec("is_constructor", AXIS_SYMBOL_META,
                "Agda: True on a data constructor's symbol."),
    MetaKeySpec("is_postulate", AXIS_SYMBOL_META,
                "Agda: True on a symbol declared in a ``postulate`` block."),
    MetaKeySpec("is_lemma", AXIS_SYMBOL_META,
                "Lean: True on a ``lemma`` declaration."),
    MetaKeySpec("is_abbrev", AXIS_SYMBOL_META,
                "Lean: True on an ``abbrev`` declaration."),
    MetaKeySpec("is_behaviour", AXIS_SYMBOL_META,
                "Pony: True on a behaviour (``be``), an actor's asynchronous "
                "message handler, emitted as kind=method (WI-rokus)."),
    MetaKeySpec("src_stands_in_for", AXIS_EDGE_META,
                "The edge's ``src`` is NOT the caller: the call sits in a "
                "declaration the analyzer emits no symbol for, so it is drawn "
                "from the nearest enclosing record that has one (an outer "
                "definition, or the file anchor). One value: "
                "'unnamed_definition' -- a C / C++ / CUDA definition whose "
                "name comes from a macro tree-sitter cannot expand "
                "(``TEST_BEGIN(x) {..}``, ``PFX(x)(args)``, an export-macro "
                "class misparse; WI-tikop). ABSENT means the src IS the "
                "declaration that contains the call. Written by "
                "``analyze.edge_source.mark_stand_in``. Per call site: one "
                "edge can collapse a stand-in site with a real file-scope "
                "call to the same callee.",
                per_call_site=True,
                write_discipline=DISCIPLINE_SINGLE_WRITER,
                discipline_note=(
                    "Sole writer: hypergumbo_core.analyze.edge_source."
                    "mark_stand_in, called by the c, cpp and cuda analyzers "
                    "over the edges one call site produced."
                )),
)


def _per_call_site_values_specs() -> tuple[MetaKeySpec, ...]:
    """The ``<key>_values`` companion each per-call-site key gains on collapse.

    DERIVED rather than hand-listed, so a key declared ``per_call_site`` tomorrow
    is documented in ``docs/schema.json`` the same day. Hand-listing them would
    be the second home for one fact that this module exists to prevent — and the
    failure mode is quiet: an undeclared companion is simply missing from the
    schema, so a consumer reading it out of a behavior map cannot learn it
    exists (the WI-zisig defect, one convention over).

    They are NOT themselves ``per_call_site``: the companion is already the
    site-wise answer, and flagging it would ask ``ir._absorb_call_site`` to
    collapse the collapse.
    """
    return tuple(
        MetaKeySpec(
            f"{spec.name}_values",
            spec.axis,
            f"Every distinct ``{spec.name}`` among the call sites that "
            f"collapsed into this edge, sorted, capped at "
            f"``ir._CALL_LINES_CAP``. Written ONLY when the values "
            f"disagreed (by ``ir._absorb_call_site`` when collapsed sites "
            f"disagree, and by ``ir._absorb_same_site`` when two producers' "
            f"accounts of one site do), in which case the singular "
            f"``{spec.name}`` is removed — its presence would state one "
            f"site's value of the whole relationship (INV-vukiv). A site "
            f"that carried no ``{spec.name}`` is listed as ``null``, sorted "
            f"first and never capped away, so one site's value cannot read "
            f"as every site's (INV-rajak). Absence of "
            f"this key therefore means every collapsed site agreed, exactly "
            f"as absence of ``call_lines`` means there was one site.",
            write_discipline=DISCIPLINE_SINGLE_WRITER,
            discipline_note=(
                "Sole writer: ir._absorb_per_call_site_key, reached through "
                "ir._absorb_call_site at every collapse of sites "
                "(deduplicate_edges, apply_external_id_remap and the merge "
                "pass) and through ir._absorb_same_site where the merge pass "
                "folds a second producer's account of one site."
            ),
        )
        for spec in _BASE_META_KEYS
        if spec.per_call_site
    )


META_KEYS: Final[tuple[MetaKeySpec, ...]] = (
    _BASE_META_KEYS + _per_call_site_values_specs()
)


def all_meta_key_names() -> frozenset[str]:
    """Return every canonical meta-key name."""
    return frozenset(spec.name for spec in META_KEYS)


def per_call_site_keys() -> frozenset[str]:
    """Meta keys whose value varies BY CALL SITE (INV-vukiv).

    ``ir.deduplicate_edges`` keeps one edge per ``(src, dst, edge_type)``. For
    every key named here the survivor may carry the value only if EVERY
    collapsed site agreed on it; otherwise the singular key is dropped and the
    distinct values move to ``<name>_values``. This generalizes the
    ``call_arg_shape`` rule: an "every argument here is a literal" proof
    asserted from one of several sites silences real flows (INV-fubag).
    Declaring a key here is what keeps a key like ``io_mode`` (one producer,
    many sites) from reporting one site's mode for the whole edge and so
    dropping real ``fs_write`` boundaries.

    Read by ir.py rather than owned by it: the registry is where a key's
    contract lives, and putting the list in the dedup function would make the
    next per-site key someone adds invisible to it — the same "second home for
    one fact" shape this module exists to prevent.
    """
    return frozenset(spec.name for spec in META_KEYS if spec.per_call_site)


def meta_keys_on_axis(axis: str) -> tuple[MetaKeySpec, ...]:
    """Return all meta-key specs whose axis equals *axis*.

    Mirrors :func:`hypergumbo_core.symbol_kinds.symbol_kinds_on_axis`
    and :func:`hypergumbo_core.evidence_types.evidence_types_on_axis`.
    Returns an empty tuple for unknown axis names (no exception) so
    callers can use it as a filter without preflight validation.
    """
    return tuple(spec for spec in META_KEYS if spec.axis == axis)


def find_meta_key(name: str) -> MetaKeySpec | None:
    """Look up a meta-key spec by name; return ``None`` if not registered."""
    for spec in META_KEYS:
        if spec.name == name:
            return spec
    return None


def access_mode_applicable_edge_types() -> frozenset[str]:
    """ADR-0038 ruling 2: edge types where ``access_mode`` APPLIES.

    A ``None`` value on one of these edges means missing data (fix the
    emitter), not "not applicable". The applicable half of the complete
    access_mode census (INV-tibob, WI-pusuv).
    """
    return _ACCESS_MODE_APPLICABLE_EDGE_TYPES


def call_family_edge_types() -> frozenset[str]:
    """The edge types that carry an invocation — the CALL FAMILY.

    The single source for "is this edge a call?", read from
    ``call_construct``'s declared ``applicable_edge_types`` (WI-toruz).
    ``instantiates`` is a member: a constructor call is a call, and data
    passed to it crosses into a callable exactly as through ``calls``.

    Consumers that need the call family PLUS their own extras must UNION,
    never replace: ``taint.TAINT_CALL_EDGE_TYPES`` also carries
    ``module_attr_ref`` (WI-lokuv) and ``dispatches_to`` (INV-zuhig), and
    neither is a call construct. Replacing rather than unioning deletes them
    — an easy mistake, because it reads as a cleanup (INV-lalad).
    """
    return _CALL_FAMILY_EDGE_TYPES


def access_mode_na_edge_types() -> frozenset[str]:
    """ADR-0038 ruling 2: edge types where ``access_mode`` is Declared-N/A.

    A ``None`` value on one of these edges means the question does not arise
    (a constructor call ``instantiates`` is not an access; the structural
    edge types carry no access semantics). The dataflow annotate passes skip
    stamping these — see :func:`is_access_mode_not_applicable`.
    """
    return _ACCESS_MODE_NA_EDGE_TYPES


def is_access_mode_not_applicable(edge_type: str) -> bool:
    """ADR-0038 ruling 2: is ``access_mode`` Declared-N/A for *edge_type*?

    The dataflow annotate passes call this to skip stamping ``access_mode`` on
    N/A edge types. The census is complete (WI-pusuv): every canonical edge
    type is applicable XOR N/A, so ``data_flows_to`` and the other residual
    relationship types return ``True``. A name outside the registry
    returns ``False``.
    """
    return edge_type in _ACCESS_MODE_NA_EDGE_TYPES


def _union_preserving_order(existing: object, incoming: object) -> list[object]:
    """Fold two contributions into one list, order-stable, no duplicates.

    Accepts a scalar on either side so a caller need not know whether the
    key is list-shaped yet — the first writer of a ``merge_union`` key
    usually has a single value in hand.

    Dicts are unhashable, so membership is tested on a canonical form
    (sorted items) rather than on the object itself; ``concepts`` is a list
    of dicts and would otherwise re-append an identical concept on every
    pass.
    """
    def as_list(value: object) -> list[object]:
        if value is None:
            return []
        if isinstance(value, (list, tuple, set, frozenset)):
            return list(value)
        return [value]

    def canonical(value: object) -> object:
        if isinstance(value, dict):
            return tuple(sorted((str(k), str(v)) for k, v in value.items()))
        if isinstance(value, (list, tuple)):
            return tuple(str(v) for v in value)
        return value

    out: list[object] = []
    seen: set[object] = set()
    for value in [*as_list(existing), *as_list(incoming)]:
        marker = canonical(value)
        if marker in seen:
            continue
        seen.add(marker)
        out.append(value)
    return out


def write_meta_key(meta: dict[str, object], key: str, value: object) -> None:
    """Write *key* into *meta*, enforcing the key's declared discipline.

    INV-hazov. This is the single place a meta key with more than one
    writer may be written; ``check-meta-write-discipline`` fails the build
    on a direct subscript assignment that bypasses it. The fold lives in
    ONE place rather than being re-derived at each call site, because a
    local fix at one write site does nothing to stop the next write site
    from repeating the mistake.

    Raises:
        ValueError: if *key* is not registered, or if a ``single_writer``
            key already holds a different value. Both are declaration
            violations rather than data conditions, so they are loud: a
            wrong declaration that failed quietly would be exactly the
            false assurance ``unaudited`` exists to avoid.
    """
    spec = find_meta_key(key)
    if spec is None:
        raise ValueError(
            f"meta key {key!r} is not registered in axis_meta_keys.META_KEYS; "
            "declare it (with a write_discipline) before writing it"
        )

    if spec.write_discipline == DISCIPLINE_MERGE_UNION:
        meta[key] = _union_preserving_order(meta.get(key), value)
        return

    if spec.write_discipline == DISCIPLINE_PRODUCER_PRIMARY:
        # First writer wins. The producer's fact is about what the analyzer
        # CANNOT see, so a later, better-informed pass does not refute it.
        if meta.get(key) is None:
            meta[key] = value
        return

    if spec.write_discipline == DISCIPLINE_SINGLE_WRITER:
        existing = meta.get(key)
        if existing is not None and existing != value:
            raise ValueError(
                f"meta key {key!r} is declared single_writer but a second "
                f"writer supplied {value!r} over {existing!r}. Either the "
                "declaration is wrong (two writers really can reach this "
                "key — pick merge_union / producer_primary / refines) or "
                "the new writer is."
            )
        meta[key] = value
        return

    # refines / unaudited: plain assignment. For ``refines`` that is the
    # audited answer; for ``unaudited`` it is the honest one — no claim has
    # been made, so no enforcement is applied.
    meta[key] = value


def filter_meta_key(
    meta: dict[str, object],
    key: str,
    keep: Callable[[object], bool],
) -> int:
    """Narrow a registered meta key in place, keeping only entries ``keep`` admits.

    Returns the number of entries removed.

    INV-hazov (b). The write disciplines add, refine or replace; this is the
    REMOVE verb. ``strip_test_file_only_concepts`` removes concepts a
    later-computed fact invalidates, and it cannot go through
    :func:`write_meta_key` because ``concepts`` is declared ``merge_union`` —
    the chokepoint would UNION the stripped entries straight back in. Without
    this function the remover would have to bypass the chokepoint, and the
    linter could not tell that bypass from a careless direct assignment.

    WHY THIS IS AN OPERATION AND NOT A NEW DISCIPLINE. A ``write_discipline`` describes how
    several WRITERS COMBINE, and ``concepts`` genuinely is ``merge_union`` for
    its writers — two enrichment passes each contributing concepts must keep
    both. Declaring the key "removal-shaped" would be false about those writers
    and would forfeit the union guarantee (INV-virat, INV-zumin). A curator is not a competing writer: it runs after the writers and
    narrows their agreed result. That is a second verb on the same key, not a
    different discipline for it.

    Two alternatives do not work: adding a ``removal`` discipline value
    (false about the writers, as above); and declaring the site an audited
    exception in the module (leaves the bypass invisible to the linter — an
    exception list cannot distinguish "removes deliberately" from "assigned
    directly and nobody noticed").

    Removal is restricted to ``merge_union`` keys because that is the only
    discipline where narrowing is meaningful: a ``single_writer`` or
    ``producer_primary`` key holds one authoritative value, and silently
    dropping it would be the erasure this whole class is about.

    Raises:
        ValueError: if *key* is unregistered, or is not declared
            ``merge_union``. Both are declaration violations, so both are
            loud — a quiet failure here would buy exactly the false assurance
            ``unaudited`` exists to refuse.
    """
    spec = find_meta_key(key)
    if spec is None:
        raise ValueError(
            f"meta key {key!r} is not registered in axis_meta_keys.META_KEYS; "
            "declare it (with a write_discipline) before filtering it"
        )
    if spec.write_discipline != DISCIPLINE_MERGE_UNION:
        raise ValueError(
            f"meta key {key!r} is declared {spec.write_discipline}; only a "
            f"{DISCIPLINE_MERGE_UNION} key may be narrowed. A single-valued "
            "key holds one authoritative value and dropping it is the "
            "erasure INV-hazov is about."
        )
    current = meta.get(key)
    if not isinstance(current, list):
        return 0
    kept = [entry for entry in current if keep(entry)]
    removed = len(current) - len(kept)
    if removed:
        meta[key] = kept
    return removed
