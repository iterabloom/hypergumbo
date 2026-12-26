# SPDX-License-Identifier: AGPL-3.0-or-later
"""The finalize stage: the single pre-serialization reconcile point (ADR-0043 §6/§6.1).

`finalize(ctx)` is the one place where placeholder-derived AnalysisRun fields are
reconciled against the *final* node/edge set, just before the behavior map is projected
and serialized. Its **body is the order contract** — a flat, hand-ordered call list, not a
registry or a toposort. ADR-0043 §6 deliberately rejected registry/Protocol/toposort
machinery: the finalize DAG is small and closed (it will not grow at runtime), so a single
legible function whose call order *is* the spec is more honest than reconstructing the
order from capability tags. The two load-bearing dependencies are visible as adjacent call
sites rather than declared edges:

* **R2 (hard):** `_finalize_recompute_run_signature` runs strictly *after*
  `_finalize_stamp_run_lifecycle`, so no lifecycle stamp lands after the signature is
  hashed. (The stamp currently backfills only ``pass_version``, which is not a signature
  input; the order keeps a future stamp of a hashed field from making the signature
  stale.) Pinned by a white-box ordering test, not just by position.
* **R3 (hard):** `_finalize_referential_integrity` is the *last* violation-appending
  sub-step — it validates exactly the substrate that serializes (§7). Pinned by a test.

Entry precondition (R1): the node/edge set is final on entry (Phase D filtering + Phase E
boundary synthesis already ran; see ``commands.survey.run_survey``). finalize adds nothing to
the set and takes out one thing: sub-step 7a2 moves the stubs another edge answered, and the
placeholder nodes only they pointed at, into ``behavior_map["superseded_stubs"]`` (ADR-0057
§14.2). What answers a stub is known only after the verdict of sub-step 7, so no earlier stage
can do it. Everything else reconciles fields and commits the reconciled view into
``behavior_map``.

Sub-steps, in call order
------------------------
The numbers follow the ADR-0043 §6.1 slot plan; slots 5 and 9 have no sub-step.

* 1 re-relativize backstop; 2 pass_version backfill (WI-mipul); 3 run_signature recompute
  (re-hash each AR from its *final* config_fingerprint/toolchain); 4 repo_fingerprint stamp;
  6 skipped files and unanalyzed languages → limits.
* 6c receiver-blind magnet demotion (INV-fahub), before 7.
* 7 edge-resolution verdict (ADR-0037 rulings 1/2): classify every ``edge.dst`` against the
  final node set, derive ``is_resolved`` + ``dst_ref`` from that one verdict, and re-derive
  an ``evidence_derived`` confidence from it (INV-fazim). It runs before commit so the
  serialized edges carry the verdict, and before referential integrity so the FK predicate
  validates it. This slot comes from ADR-0037, not from the §6.1 plan.
* 7a stub demotion (ADR-0057 §14: first the stubs a resolved edge names in
  ``derived_from``, then the stubs a pass stated it consumed in
  ``meta["consumed_by"]``, then same-site stubs, line by line: a stub answered at some of
  its call lines is split, and the mark goes on the part that stands for the answered
  lines); 7a2 the marked stubs leave ``edges`` and the placeholder nodes only they used
  leave ``symbols`` (§14.2), so 7b to 10 see the set that serializes;
  7b visibility fold (INV-jusot); 7c repro-grammar
  pruning; 7d inherited-owner stamp (``owner_ancestry`` — a call on an in-repo type that
  does not define the member names the type's external ancestors); 7e, under
  ``survey --reproducible`` only, content-derived run ids rewritten into every
  ``origin_run_id`` and fixed wall-clock fields (``reproducible``).
* 8 commit-dicts; 10 referential integrity — the ``validate_ir`` aggregator, including the
  ADR-0037 ruling-5 ``is_resolved ⇒ first-party`` FK predicate. Violations are sorted before
  the validation report is built, so the serialized order is stable.

Work deliberately kept out of finalize
--------------------------------------
* ``projection-finalize`` is a downstream consumer (``compact.recompute_view_summary``),
  not a sub-step.
* No finalize-time ``confidence`` sub-step: per-edge confidence derivation and the
  ranking/detection separation are producer-side (ADR-0039). Sub-step 7's re-derivation
  (INV-fazim) only corrects a construction-time number to match the verdict. The
  behavior_map confidence aggregates already cover the final set — ``metrics.avg_confidence``
  (computed *after* finalize) and ``sketch.confidence_mass`` — so there is no reconcile gap.
* No ``declared-fields`` sub-step (slot 9): the writer contract is already checked by
  sub-step 10's ``validate_ir`` (INV-zotip), and the population contract lives in the
  writer-contract validator and the producers (WI-libib, INV-dubam); a finalize-time
  population re-check would grow the shrink-only validation ratchet.
* No ``emission_counts`` sub-step: recomputing ``files_analyzed`` by ``origin_run_id`` is
  unsound, because ``files_analyzed`` is contractually a file count equal to
  ``profile.files`` and that recompute yields a node/path count. Per-run emission counts
  are the ``nodes_emitted`` / ``edges_emitted`` provenance fields instead (INV-gizik).
* The ``config_fingerprint`` backstop lives producer-side (WI-mipul).

See ADR-0043 §6.1 and its amendments.

`FinalizedMap` is a shallow ``frozen=True`` handle (ADR-0043 §6): rebinding a field
raises; ``nodes`` and ``edges`` are the committed :class:`~.record_dicts.RecordDicts`
(the records, read as dicts made on each read, so the map is not held twice), and the
other inner dicts remain mutable so the downstream budget-tier/compact
projections in ``commands.survey`` can run after finalize returns. The tiered projection re-derives
its ``nodes_summary`` from the final post-shrink arrays via
``compact.recompute_view_summary`` (a summary-only re-derive; INV-pazur). Consumers must
honor a no-mutation contract.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Optional, Sequence

from .arbitration import BUILTIN_POLICY, ArbitrationPolicy, is_superseded_stub
from .axis_meta_keys import call_family_edge_types
from .arbitration import SUPERSEDED_STUB_RANK_FACTOR as SUPERSEDED_STUB_RANK_FACTOR  # re-export: the §14 level
from .ir import (
    CONFIDENCE_SOURCE_EVIDENCE_DERIVED,
    ExternalRef,
    NodeId,
    _compute_edge_key,
    _compute_run_signature,
    _parse_dangling_id,
    deterministic_execution_id,
    mint_edge_id,
    relativize_node_id,
)
from .module_sets import module_sets_for
from .pass_metadata import PassMetadataLookup
from .record_dicts import RecordDicts
from .owner_ancestry import stamp_external_owner_ancestors
from .receiver_blind_magnets import demote_harmful_magnets
from .resolved_by import RESOLVED_BY_VALUES_KEY
from .repo_fingerprint import compute_repo_fingerprint_field
from .reproducible import REPRODUCIBLE_DURATION_MS, reproducible_timestamp
from .visibility import (
    VISIBILITY_MODIFIER_TERMS,
    VISIBILITY_PUBLIC,
    compute_visibility,
)
from .spec_validator import (
    ValidationViolation,
    build_validation_report,
    compute_name_slot_stats,
    compute_stable_id_stats,
    validate_ir,
)

#: AnalysisRun keys whose values differ between two runs of one tree.
_VOLATILE_RUN_KEYS = frozenset({"execution_id", "started_at", "duration_ms", "cpu_ms"})

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .ir import Edge, RepoFingerprint, Symbol, UsageContext
    from .limits import Limits


def _relativize_ir_paths(
    repo_root: Path,
    symbols: "list[Symbol]",
    edges: "list[Edge]",
    usage_contexts: "list[UsageContext]",
) -> None:
    """Rewrite absolute paths under ``repo_root`` to repo-relative in IR objects in place.

    Analyzers embed each Symbol's absolute file path in its ``id`` and in Edge endpoints,
    which would make the behavior map non-portable across machines and branches that hold
    the same repo under different checkout roots (WI-hopug). Stripping the
    ``str(repo_root) + "/"`` prefix from every id-bearing string collapses those IDs to
    repo-relative form so two runs of the same commit on two machines produce
    byte-identical behavior maps (modulo analyzer nondeterminism).

    Paths that do not sit under ``repo_root`` — external-library symbols, synthetic module
    hints like ``python:external:0-0:foo:unresolved``, and the like — never match the
    prefix and are left untouched. ``UsageContext.id`` is a sha256 over
    ``path:start_line:context_name:position``; because ``path`` is part of the preimage we
    recompute the id from the relativized path so the hash is stable across machines.

    ID-embedding values in ``Symbol.meta`` AND ``Edge.meta`` are relativized the same way,
    covering both string values and one level of ``dict`` values, because linkers that run
    *after* this pass look them up against the relativized id index:

    * a route symbol's ``handler_ref`` (a string) — the route_handler linker resolves the
      direct case by ID, so an un-relativized ``handler_ref`` misses every lookup and the
      route → handler ``dispatches_to`` edge never lands (INV-pohik);
    * the concrete-class ids threaded for inherited-call resolution —
      ``enclosing_class_id`` / ``receiver_type_id`` on **Edge** meta, and
      ``field_type_ids`` (a ``{field: id}`` **dict**) on a class Symbol's meta — which the
      inherited_calls linker compares against the relativized ``class_symbols`` index; an
      un-relativized id silently falls back to the name path and the concrete-id
      collision-recovery never fires (WI-supat).

    Short-name refs (Express ``handler_ref``, ``view_name``) and values that don't carry
    the prefix are left untouched.

    Runs once at Phase B (``commands.survey``) and again as finalize sub-step 1 — the second call is an
    idempotent backstop (the prefix-guarded ``str.replace`` is a no-op on already-relative
    values) catching any absolute path minted after Phase B in a *string* or one-level
    *dict-of-str* meta value (e.g. by a linker or boundary synthesis). SHAPE SCOPE: only
    ``sym.id``/``sym.path``/``edge.src``/``edge.dst``/``edge.derived_from`` and string, one-level dict-of-str and
    flat list-of-str ``meta`` values are relativized (the list for a refused tie's
    ``candidates``); **nested list and nested-dict meta shapes
    are intentionally out of scope** because no current producer mints a repo-root-absolute
    path in those shapes (``edge.meta['referring_paths']`` is minted AFTER this pass from
    already-relative ``edge.src`` slots — see ``_relativize_meta``).

    EDGE IDS: an edge id and an edge key hash the endpoints as the producer gave
    them, absolute path included; the edges whose endpoints change here get the
    id and key the same rules mint from the relative ones, and every citation of
    an id follows (``_remint_moved_edge_ids``), so neither depends on the folder
    the tree sits in. A usage context whose path changes gets its id minted
    again the same way.

    SHARED STRINGS: an edge endpoint equal to a symbol's id is made the same
    string object as that id, and symbols with one path share one path string.
    Analyzers build each endpoint and each path as a string of its own, so a
    survey otherwise holds a copy per edge end (~110 B) and per symbol; the
    values do not change.
    """
    prefix = str(repo_root) + "/"

    def _relativize_meta(meta: "dict[str, Any] | None") -> None:
        """Relativize prefix-bearing ID strings in a meta dict, in place.

        SHAPE CONTRACT (load-bearing — read before threading a new id-embedding
        meta key): an id/path-embedding meta value MUST be a top-level ``str``
        (``handler_ref``, ``enclosing_class_id``, ``receiver_type_id``), a
        one-level ``{key: id_str}`` ``dict`` (``field_type_ids``) or a flat
        ``[id_str, ..]`` ``list`` (``candidates``). Those
        three shapes are relativized here; NESTED lists and dicts are deliberately
        NOT (no current producer mints a repo-root-absolute path in them). If you
        add a concrete symbol id to meta in a nested list or a two-level dict,
        this helper will SILENTLY SKIP it — the stale absolute id then misses the
        relativized ``class_symbols`` index and the consumer inertly falls back
        to the name path, which masks the miss (WI-supat). So:
        extend this helper to that shape AND add a POSITIVE end-to-end assertion
        (a resolved edge, not just "no wrong edge") that fails on revert.
        Non-string / non-dict values and short-name refs are untouched (they never
        carry the ``repo_root`` prefix).
        """
        if not meta:
            return
        for key, value in list(meta.items()):
            if isinstance(value, str) and prefix in value:
                meta[key] = value.replace(prefix, "")
            elif isinstance(value, dict):
                for k2, v2 in list(value.items()):
                    if isinstance(v2, str) and prefix in v2:
                        value[k2] = v2.replace(prefix, "")
            elif isinstance(value, list):
                # A flat list of ids: the declarations a refused tie was
                # among (``candidates``).
                meta[key] = [
                    v.replace(prefix, "") if isinstance(v, str) else v
                    for v in value
                ]

    # One string object per value (see SHARED STRINGS above).
    ids: dict[str, NodeId] = {}
    paths: dict[str, str] = {}
    for sym in symbols:
        if prefix in sym.id:
            sym.id = relativize_node_id(sym.id, prefix)
        sym.id = ids.setdefault(sym.id, sym.id)
        if sym.path:
            if prefix in sym.path:
                sym.path = sym.path.replace(prefix, "")
            sym.path = paths.setdefault(sym.path, sym.path)
        _relativize_meta(sym.meta)
    moved: list[Edge] = []
    for edge in edges:
        if prefix in edge.src or prefix in edge.dst:
            moved.append(edge)
        if prefix in edge.src:
            edge.src = relativize_node_id(edge.src, prefix)
        edge.src = ids.get(edge.src, edge.src)
        if prefix in edge.dst:
            edge.dst = edge.dst.replace(prefix, "")
        edge.dst = ids.get(edge.dst, edge.dst)
        if edge.derived_from and any(prefix in ref for ref in edge.derived_from):
            # An analyzer's: a linker's are minted from the ids rewritten here.
            edge.derived_from = [ref.replace(prefix, "") for ref in edge.derived_from]
        _relativize_meta(edge.meta)
    if moved:
        _remint_moved_edge_ids(edges, moved, symbols)
    for uc in usage_contexts:
        path_was_absolute = prefix in uc.path
        if path_was_absolute:
            uc.path = uc.path.replace(prefix, "")
            from .ir import _compute_usage_context_id
            uc.id = _compute_usage_context_id(
                uc.path, uc.span.start_line, uc.context_name, uc.position,
            )
        if uc.symbol_ref and prefix in uc.symbol_ref:
            uc.symbol_ref = relativize_node_id(uc.symbol_ref, prefix)


def _remint_moved_edge_ids(
    edges: "list[Edge]", moved: "list[Edge]", symbols: "list[Symbol]",
) -> None:
    """Mint again the ids and keys of the edges whose endpoints were made relative.

    The id hashes the endpoints as the producer gave them, with the absolute
    path, so it would name the folder the tree was analysed in. The new id is
    ``mint_edge_id`` of the relative endpoints. Two edges that end with the
    same four facts but had different ids (a producer retargeted one after
    minting) stay apart: the later one hashes ``<edge_type>#<n>``. An edge that
    repeats another's old id gets the same new one. Every reference to an old
    id follows: ``derived_from`` and the string, flat-list and one-level dict
    values of Edge and Symbol ``meta``. The ``edge_key`` is computed again
    from the relative endpoints as well.
    """
    rewritten = {id(edge) for edge in moved}
    taken = {edge.id for edge in edges if id(edge) not in rewritten}
    reminted: dict[str, str] = {}
    for edge in moved:
        old = edge.id
        new = mint_edge_id(edge.src, edge.dst, edge.edge_type, edge.line)
        n = 0
        while new in taken and reminted.get(old) != new:
            n += 1
            new = mint_edge_id(edge.src, edge.dst, f"{edge.edge_type}#{n}", edge.line)
        taken.add(new)
        reminted.setdefault(old, new)
        edge.id = new
        edge.edge_key = _compute_edge_key(edge.src, edge.dst, edge.edge_type)

    def follow(meta: "dict[str, Any] | None") -> None:
        if not meta:
            return
        for key, value in meta.items():
            if isinstance(value, str):
                meta[key] = reminted.get(value, value)
            elif isinstance(value, list):
                meta[key] = [reminted.get(v, v) if isinstance(v, str) else v for v in value]
            elif isinstance(value, dict):
                for k2, v2 in value.items():
                    if isinstance(v2, str):
                        value[k2] = reminted.get(v2, v2)

    for edge in edges:
        if edge.derived_from:
            edge.derived_from = [reminted.get(ref, ref) for ref in edge.derived_from]
        follow(edge.meta)
    for sym in symbols:
        follow(sym.meta)


@dataclass
class FinalizeContext:
    """Mutable carrier threaded through the finalize sub-steps.

    ``symbols`` are the ranked Symbol objects (output order); ``analysis_runs`` is a list
    of ``AnalysisRun.to_dict()`` dicts — note the JSON key is ``"pass"``, NOT ``"pass_id"``
    (a Python-keyword alias; the recurring footgun). ``violations`` accumulates across
    sub-steps and is rendered into ``behavior_map["validation_report"]`` by the orchestrator.
    """

    symbols: "list[Symbol]"
    edges: "list[Edge]"
    usage_contexts: "list[UsageContext]"
    analysis_runs: list[dict[str, Any]]
    behavior_map: dict[str, Any]
    limits: "Limits"
    repo_root: Path
    pass_metadata: PassMetadataLookup
    violations: list[ValidationViolation] = field(default_factory=list)
    # set by sub-step 4; surfaced by _freeze. "" is the not-yet-stamped marker.
    repo_fingerprint: RepoFingerprint | Literal[""] = ""
    #: ADR-0057 §5 (WI-hukuf): the resolved arbitration policy; sub-step 7a
    #: reads its supersession factor and producer order.
    arbitration_policy: "ArbitrationPolicy" = field(default_factory=lambda: BUILTIN_POLICY)
    #: ``survey --reproducible``: sub-step 7e replaces each run's uuid id and
    #: wall-clock fields with content-derived and fixed values.
    reproducible: bool = False
    #: Sub-step 7a2 (ADR-0057 §14): the answered stubs taken out of ``edges``
    #: and the placeholder nodes taken out of ``symbols`` with them. Committed
    #: as ``behavior_map["superseded_stubs"]``.
    retired_stubs: "list[Edge]" = field(default_factory=list)
    retired_placeholders: "list[Symbol]" = field(default_factory=list)


@dataclass(frozen=True)
class FinalizedMap:
    """The single reconciled view §8's round-trip test asserts on (shallow ``frozen``)."""

    behavior_map: dict[str, Any]
    nodes: Sequence[dict[str, Any]]
    edges: Sequence[dict[str, Any]]
    repo_fingerprint: RepoFingerprint | Literal[""]
    validation_report: dict[str, Any]


def _finalize_re_relativize(ctx: FinalizeContext) -> None:
    """Sub-step 1 — idempotent re-relativize backstop (§2). No-op on relative paths."""
    _relativize_ir_paths(ctx.repo_root, ctx.symbols, ctx.edges, ctx.usage_contexts)


def _finalize_stamp_run_lifecycle(ctx: FinalizeContext) -> None:
    """Sub-step 2 — backfill empty ``pass_version`` from pass_metadata (WI-mipul).

    Analyzers that override ``analyze()``, and the enclosure synthetic, emit an empty
    ``pass_version`` (they bypass ``_analyze_body``'s auto-stamping). pass_metadata carries
    the canonical code-hash for every pass_id, so we fill the empty ones here. Pure fill —
    never overwrites a present value — so it is shrink-only w.r.t. the validation ratchet.
    """
    for run in ctx.analysis_runs:
        if not run.get("pass_version"):
            meta = ctx.pass_metadata.get(run["pass"])
            if meta is not None and meta.pass_version:
                run["pass_version"] = meta.pass_version


def _finalize_recompute_run_signature(ctx: FinalizeContext) -> None:
    """Sub-step 3 — re-hash each AR's run_signature from its FINAL fields (META-hufaz).

    ``AnalysisRun.create`` hashes run_signature at construction from placeholder
    config_fingerprint/toolchain (ir.py); analyzers then stamp the real values but never
    re-hash, so without this sub-step the emitted signature is stale (history: WI-luzud).
    Recompute from the AR dict's final ``pass``/``version``/``config_fingerprint``/
    ``toolchain``. R2: strictly after the stamp sub-step (so no lifecycle stamp lands
    after the hash).
    """
    for run in ctx.analysis_runs:
        run["run_signature"] = _compute_run_signature(
            run["pass"], run["version"], run["config_fingerprint"], run["toolchain"],
        )


def _finalize_repo_fingerprint(ctx: FinalizeContext) -> None:
    """Sub-step 4 — stamp the spec-defined repo_fingerprint into every AR (INV-tofur).

    Uses the labelled FIELD rendering (``hgrepofp<N>:<64hex>``,
    :func:`compute_repo_fingerprint_field`); the bare digest stays reserved
    for the colon-free cache-dir path segment.
    """
    repo_fp = compute_repo_fingerprint_field(ctx.repo_root)
    ctx.repo_fingerprint = repo_fp
    for run in ctx.analysis_runs:
        if run.get("repo_fingerprint") is None:
            run["repo_fingerprint"] = repo_fp


def _detected_unanalyzed_languages(ctx: FinalizeContext) -> list[str]:
    """Code languages the profile detected but no analyzer pass covered (WI-nihir).

    Detected = ``behavior_map["profile"]["languages"]`` keys minus the config-only
    languages (JSON/YAML/… have no code analyzer by design, so they are never
    "skipped"). Analyzed = the union of languages covered by the analyzer whose
    ``pass`` id appears in ``analysis_runs`` — a skipped or grammar-failed analyzer
    never appends a run (``all_analyzers.collect_analyzer_result`` routes it to
    ``limits.skipped_passes`` instead), so its language falls out of this set and
    surfaces as skipped. The pass_id→languages map is the registry's DECLARED
    ``languages`` — the taxonomy's vocabulary, gated at registration (WI-juzig).
    There is deliberately no fallback to the pass name for a pass that declares
    no languages: it would turn a ``no_language`` pass into a phantom language,
    and a pass named differently from its profile language (``make`` vs
    ``makefile``) would yield a FALSE "skipped" verdict on a language whose pass
    ran (INV-nidul). Non-analyzer passes (linkers,
    synthesis) simply don't appear in the map and contribute nothing. The
    difference is returned sorted for deterministic output.
    """
    from .analyze.registry import ensure_discovered, get_all_analyzers
    from .catalog import CONFIG_LANGUAGES

    profile = ctx.behavior_map.get("profile", {})
    detected = set(profile.get("languages", {})) - CONFIG_LANGUAGES
    if not detected:
        return []
    ensure_discovered()
    pass_to_langs = {a.name: set(a.languages) for a in get_all_analyzers()}
    analyzed: set[str] = set()
    for run in ctx.analysis_runs:
        analyzed.update(pass_to_langs.get(run.get("pass", ""), ()))
    return sorted(detected - analyzed)


def _finalize_skipped_into_limits(ctx: FinalizeContext) -> None:
    """Sub-step 6 — drain skipped-file counts + unanalyzed languages into limits.

    Two honesty signals are reconciled at this single pre-serialization chokepoint:

    * ``partial_results_reason`` — set from EITHER soft file-drop channel: a run's
      ``files_skipped`` count (parse-error drops) or ``limits.truncated_files``
      (oversize drops, which ``add_truncated_file`` records without touching
      ``files_skipped``). Both are the same user-visible outcome, so both must
      signal it (WI-zafid), as does a file skipped because its analysis
      raised (an ``analysis_error`` record in ``limits.failed_files``), even
      where only its edges were lost. It never clobbers a reason already set by
      ``record_crashed_pass`` (WI-madal L3): a crashed pass is the more severe
      signal; the file-drop note only fills an otherwise-empty summary.

      ``analysis_incomplete`` is deliberately NOT set here. The spec defines it as
      "analysis terminated early", and every drop reaching this function is
      fail-open — analysis ran to completion over the remaining files, and even
      the crash path is specified to "continue". The spec therefore allows
      ``partial_results_reason`` with the flag unset.
    * ``skipped_languages`` (WI-nihir) — a language the profile DETECTED but for
      which no analyzer pass ran (grammar unavailable / unsupported / crashed)
      would otherwise be silently absent. This is the one stage holding both the
      detected set (profile) and the analyzed set (analysis_runs), so the
      "detected minus analyzed" diff is drained here once — covering every cause
      without any per-analyzer code. See ``_detected_unanalyzed_languages``.
    """
    from .analyze.base import FILE_ERROR_REASON
    dropped_files = any(
        run.get("files_skipped", 0) > 0 for run in ctx.analysis_runs
    ) or bool(ctx.limits.truncated_files) or any(
        # A file whose analysis raised in a later step (its edges) keeps its
        # symbols and is counted analysed, not skipped; its record says so.
        f.reason.startswith(FILE_ERROR_REASON) for f in ctx.limits.failed_files
    )
    if dropped_files and not ctx.limits.partial_results_reason:
        ctx.limits.partial_results_reason = "some files skipped during analysis"
    for language in _detected_unanalyzed_languages(ctx):
        ctx.limits.add_skipped_language(language)
    ctx.behavior_map["limits"] = ctx.limits.to_dict()


def _derive_dst_ref_from_id(dst_id: str) -> Optional[ExternalRef]:
    """Reconstruct an ``ExternalRef`` from a placeholder dst id (ADR-0037 ruling 2 backstop).

    The edge-resolution verdict needs a structured ``dst_ref`` on every external edge, but
    many producers stamp only the ``dst`` string (WI-zuhon). When the dst
    id is well-formed (``{lang}:{path}:{span}:{name}:{kind}``) we recover the ref from it.
    Two ids yield ``None`` — the legitimate "unidentified reference" cell
    (``is_resolved=False, dst_ref=None``): a malformed/short id (``_parse_dangling_id``
    returns the ``"<unknown>"`` path sentinel), and one whose module path is the
    ``"external"`` sentinel (module unknown — WI-huzuv forbids promoting the literal
    sentinel to a fabricated path).
    """
    language, path, name, _kind = _parse_dangling_id(dst_id)
    if path in ("<unknown>", "external"):
        return None
    return ExternalRef(lang=language, module_path=path, name=name)


def _finalize_demote_receiver_blind_magnets(ctx: FinalizeContext) -> None:
    """Sub-step 6c — INV-fahub: demote cleanly-harmful receiver-blind magnets.

    A receiver-blind method magnet is a high-confidence ``calls`` edge that bound
    an unresolvable-receiver call to an *arbitrary* same-named internal method
    (``Peer.removeFailedPeers`` → a *test* ``Collector.Add``; ``tmpl.Parse()`` →
    a local ``Template.Parse`` instead of ``text/template``). This gate demotes
    only the two sub-classes where the internal target is almost-certainly wrong
    — a production→test-helper misbind and a stdlib-interface-method shadow — by
    **redirecting** the edge's ``dst`` to an ``external:unresolved`` id. The
    correct-but-unprovable trait-method funnel (Rust ``x.next()``) is left intact
    (ADR-0012 scope; owner ruling) — see ``demote_harmful_magnets``.

    Runs on the RESOLVED graph (producer/linker binds in place) but BEFORE
    sub-step 7 ``_finalize_edge_resolution``, which then re-derives
    ``is_resolved=False`` + ``dst_ref`` from the now-external dst — so this
    sub-step never hand-sets a resolution surface. R1-safe: mutates edge fields
    only, adds/removes no node or edge.
    """
    demote_harmful_magnets(ctx.symbols, ctx.edges)


def _finalize_edge_resolution(ctx: FinalizeContext) -> None:
    """Sub-step 7 — single edge-resolution verdict (ADR-0037 rulings 1/2).

    Classifies every ``edge.dst`` exactly once against the FINAL node set and derives both
    resolution surfaces from one verdict, overriding the producer-stamped (now advisory)
    ``is_resolved`` / ``dst_ref``:

    * dst is a real in-repo node (``kind != "external_symbol"``) → ``is_resolved=True``,
      ``dst_ref=None`` (first-party). ``is_resolved`` names in-repo-ness, not
      target-identification (ADR-0037 ruling 1).
    * dst is an ``external_symbol`` placeholder, or absent from the node set →
      ``is_resolved=False``; ``dst_ref`` kept if the producer supplied one, else derived
      from the dst id (backstop above). A dst id we cannot parse leaves ``dst_ref=None``.

    Runs BEFORE ``_finalize_commit_dicts`` (8) so the serialized ``edges`` array carries the
    verdict (mutating after commit would diverge the JSON from the live objects), and BEFORE
    ``_finalize_referential_integrity`` (10) so the ADR-0037 FK predicate validates exactly
    this verdict. R1-safe: only mutates fields, never adds/removes a node or edge — appends
    no violations, so R3 holds. Because no surface is written independently of this verdict,
    an edge cannot be ``is_resolved=True`` at an external placeholder (WI-kukuk), and every
    external edge whose dst id parses carries a ``dst_ref`` (WI-zuhon).
    """
    node_kind_by_id: dict[str, str] = {s.id: s.kind for s in ctx.symbols}
    for edge in ctx.edges:
        dst_kind = node_kind_by_id.get(edge.dst)
        if dst_kind is not None and dst_kind != "external_symbol":
            edge.is_resolved = True
            edge.dst_ref = None
        else:
            edge.is_resolved = False
            if edge.dst_ref is None:
                edge.dst_ref = _derive_dst_ref_from_id(edge.dst)
            _drop_resolution_mark(edge)
        _rederive_confidence_from_verdict(edge)


def _drop_resolution_mark(edge: "Edge") -> None:
    """An edge that leaves the repository chose no in-repository target.

    ``resolved_by`` (:mod:`hypergumbo_core.resolved_by`) is stamped by the
    producer, which believed its target was first-party. When the verdict says
    otherwise (a magnet demoted at step 6c, a target dropped by a filter), the
    mark would say how a target that is not there was chosen. Removing it
    here, where the one verdict is derived, keeps "a calls edge carries the
    mark if and only if it is resolved" true by construction. The companion a
    collapse of disagreeing call sites left in ``meta`` goes with it; the meta
    dict is replaced, not mutated: producers share dict literals across edges.
    """
    edge.resolved_by = None
    meta = edge.meta
    if meta and RESOLVED_BY_VALUES_KEY in meta:
        edge.meta = {
            k: v for k, v in meta.items() if k != RESOLVED_BY_VALUES_KEY
        } or None


#: ADR-0057 §14 (WI-lihis): ``SUPERSEDED_STUB_RANK_FACTOR`` (re-exported above
#: from ``arbitration``) is how far a superseded external stub's ``rank_score``
#: falls — a multiplicative dampener, the ADR-0039 ruling-3 shape the
#: type-hierarchy fan-out already uses, never a change to ``confidence``. A
#: declared level rather than a formula; the active value is the arbitration
#: policy's ``superseded_stub_rank_factor``, which is configurable (WI-hukuf).


def _stub_callee_name(edge: "Edge") -> str:
    """The name the stub claims to call — :func:`ir.callee_name_of`, which is
    the one home for this read (INV-difud). Parsing the id positionally instead
    would skip ``meta['callee_name']``, so an escaped name would fail §14's key
    comparison and the demotion would be silently missed."""
    from .ir import callee_name_of

    ref = edge.dst_ref
    return callee_name_of(
        edge.dst, meta=edge.meta, dst_ref_name=ref.name if ref is not None else None
    )


def _passes_that_may_supersede() -> frozenset[str]:
    """Pass ids whose resolutions may demote the stub they name (§14.1).

    Declared on the linker registration, never inferred from being a linker.
    ADR-0057 §5's discipline applied to a different permission: a pass that
    has not been measured does not get to rank a producer's answer below its
    own, and each grant cites its table (``docs/audits/0020``, ``0024``, ``0025``).
    """
    from .linkers.registry import get_all_linkers
    from .pass_metadata import _resolve_linker_pass_id

    return frozenset(
        _resolve_linker_pass_id(linker) for linker in get_all_linkers()
        if linker.supersedes_consumed_stub
    )


def _demote_stubs_named_as_consumed(
    edges: "list[Edge]", policy: ArbitrationPolicy,
) -> int:
    """ADR-0057 §14.1: a resolved edge demotes the stub it NAMES as its input.

    The stated half of §14. Where the same-site rule reconstructs the relation
    downstream from (src, line, edge_type, callee name key) — and cannot tell a
    refinement from a collision (ADR-0057 Open question 4) — this reads it off
    ``Edge.derived_from``, where the pass
    that consumed the stub recorded which one. No key, no line, no candidate
    set, so no ambiguity to resolve.

    ``derived_from`` mixes Symbol and Edge ids; only an id naming an
    UNRESOLVED edge in this graph is a supersession. Runs BEFORE the same-site
    pass and stamps ``meta["superseded_by"]``, which that pass skips, so one
    stub is halved once however many rules reach it.
    """
    allowed = _passes_that_may_supersede()
    if not allowed:
        return 0  # pragma: no cover - every shipped grant is declared
    by_edge_id = {edge.id: edge for edge in edges}
    demoted = 0
    for resolved in edges:
        if not resolved.is_resolved or not resolved.derived_from:
            continue
        if not (set(resolved.origin) & allowed):
            continue
        for ref in resolved.derived_from:
            stub = by_edge_id.get(ref)
            if stub is None or stub.is_resolved:
                continue
            if "superseded_by" in (stub.meta or {}):
                continue
            base = stub.rank_score if stub.rank_score is not None else stub.confidence
            stub.rank_score = base * policy.superseded_stub_rank_factor
            stub.meta = {
                **(stub.meta or {}),
                "superseded_by": resolved.id,
                "superseded_by_origin": list(resolved.origin),
            }
            demoted += 1
    return demoted


def _demote_stubs_stated_as_consumed(
    edges: "list[Edge]", policy: ArbitrationPolicy,
) -> int:
    """ADR-0057 §14.1, the stated channel: a stub a pass STATED it consumed.

    A linker that resolves a stub to a target its caller already reaches by a
    resolved edge (another backend's, the analyzer's, its own for an earlier
    stub) mints no second edge, so no edge names the stub in
    ``derived_from``. The linker returns the pair instead and the registry
    stamps the stub's ``meta["consumed_by"]`` (pass id -> target id,
    ``linkers.registry.stamp_consumed``). A stub stamped by a pass that may
    supersede is marked against the resolved edge with its ``src``, that
    target and its ``edge_type``, or, for a stub of the call family, another
    type of the family after its own (a call that constructs is held as
    ``instantiates``: Kotlin ``Request(url)``): the first in list order, so
    the one the dedup fold kept. The mark is not gated on that edge's origin -- the
    statement is the granted pass's, the edge is only the one that survived
    -- and no edge, no mark (removed, remapped or demoted since). Passes are
    read in sorted order; the first that finds an edge marks. Runs after the
    ``derived_from`` read and skips a stub it marked, so a stub is halved
    once.
    """
    allowed = _passes_that_may_supersede()
    family = call_family_edge_types()
    held: dict[tuple[str, str, str], Edge] = {}
    for edge in edges:
        if edge.is_resolved:
            held.setdefault((edge.src, edge.dst, edge.edge_type), edge)
    demoted = 0
    for stub in edges:
        if stub.is_resolved:
            continue
        meta = stub.meta or {}
        stated = meta.get("consumed_by")
        if not isinstance(stated, dict) or "superseded_by" in meta:
            continue
        for pass_id in sorted(stated):
            if pass_id not in allowed:
                continue
            types = [stub.edge_type]
            if stub.edge_type in family:
                types += sorted(family - {stub.edge_type})
            resolved = next(
                (found for found in (held.get((stub.src, stated[pass_id], t)) for t in types)
                 if found is not None),
                None,
            )
            if resolved is None:
                continue
            base = stub.rank_score if stub.rank_score is not None else stub.confidence
            stub.rank_score = base * policy.superseded_stub_rank_factor
            stub.meta = {
                **meta,
                "superseded_by": resolved.id,
                "superseded_by_origin": list(resolved.origin),
            }
            demoted += 1
            break
    return demoted


def demote_superseded_stubs(
    symbols: "list[Symbol]", edges: "list[Edge]", *, policy: ArbitrationPolicy = BUILTIN_POLICY,
) -> int:
    """ADR-0057 §14: a resolved edge demotes a same-site edge to an external stub.

    Runs after the resolution verdict, so ``is_resolved`` is settled. A call
    line of an UNRESOLVED edge is answered when a RESOLVED edge shares the
    stub's ``src``, that line, its ``edge_type`` and its declared callee name key, the
    stub ABSTAINED on its target's module, and the resolved edge carries an
    ANCHORED PRODUCER of the language that the stub's own ``origin`` lacks —
    the syntactic backend said "outside the repo", the type-aware one "this
    item, here". The callee name key matters because one line often holds
    several different calls (``a.b(c.d())``), and a producer's own two calls
    on a line are not a contradiction either.

    The last two conditions require INDEPENDENT OBSERVATION, not merely a
    different pass id. A linker that resolves a stub builds its edge from that
    stub's ``src``, ``line`` and parsed callee, so the same-site key matches
    BY CONSTRUCTION; without these conditions a linker would supersede its own
    input, including stubs whose external key is COMPLETE and CORRECT
    (``tree_sitter_rust.language``, ``builtins.id``), ranked below a
    same-short-name in-repo FIELD. A refinement of one observation is not a
    second observation (§13 case 2), and a stub that STATES its module
    contradicts rather than abstains, which §11 makes two edges (§15.1).
    Under both conditions a single-backend run is byte-identical here, so the
    ``merge_participants`` gate is redundant rather than load-bearing; it stays
    because what it reads from the registry is a DECLARATION (the incumbent's
    ``name_key``), not an observation. (ADR-0057 Open question 4.)

    The stub's ``rank_score`` is multiplied by :data:`SUPERSEDED_STUB_RANK_FACTOR`
    (``confidence`` untouched — ADR-0039 ruling 3), and ``meta["superseded_by"]``
    / ``meta["superseded_by_origin"]`` name the superseding edge and its
    producers, so a low rank is a stated fact, not an unexplained number.

    THE MARK MEANS EVERY CALL THE RECORD STANDS FOR WAS ANSWERED. A stub
    stands for every call of one name in one caller (``meta["call_lines"]``).
    Answered at all of them, it is marked. Answered at some, it is split
    (:func:`_split_off_answered_lines`): the stub keeps its open lines and
    its rank, and a marked record for the answered lines is appended to
    *edges*. A stub whose line list is at ``ir._CALL_LINES_CAP`` may stand
    for calls it does not list, so this rule leaves it whole and unmarked.
    The two stated routes above mark the whole stub: the pass consumed the
    stub, not a line of it.

    Nothing is deleted here; :func:`retire_answered_stubs` then moves the
    marked records out of the edge list. Returns the number of stubs marked
    or split.
    """
    from .analyze.registry import (
        MergeAnchor,
        anchored_producer_tokens,
        merge_participants,
    )
    from .ir import _CALL_LINES_CAP, _edge_call_lines, stated_module_of

    demoted = _demote_stubs_named_as_consumed(edges, policy)
    demoted += _demote_stubs_stated_as_consumed(edges, policy)

    by_id: dict[str, Symbol] = {s.id: s for s in symbols}
    languages = {s.language for s in symbols if s.language}
    name_key_of: dict[str, Any] = {}
    tokens_of: dict[str, frozenset[str]] = {}
    for language in sorted(languages):
        participants = merge_participants(language)
        if len(participants) >= 2:
            anchor = policy.order(participants)[0].merge
            assert isinstance(anchor, MergeAnchor)  # merge_participants returns anchored ones
            name_key_of[language] = anchor.name_key
            tokens_of[language] = anchored_producer_tokens(language)
    if not name_key_of:
        return demoted

    site: dict[tuple[str, int, str], list[Edge]] = {}
    for edge in edges:
        if not edge.is_resolved:
            continue
        target = by_id.get(edge.dst)
        if target is None or target.language not in name_key_of:
            continue
        for line in _edge_call_lines(edge):
            site.setdefault((edge.src, line, edge.edge_type), []).append(edge)
    if not site:
        return demoted

    parts: list[Edge] = []
    for stub in edges:
        if stub.is_resolved:
            continue
        if "superseded_by" in (stub.meta or {}):
            continue  # §14.1 already stated this one; halving twice would
                      # quarter the rank and make the declared factor a lie
        if stated_module_of(stub) is not None:
            # §15.1: a COMPLETE external key STATES a module, so an in-repo
            # answer contradicts it rather than filling it, and §11 keeps both
            # edges. Only a key that abstained is superseded.
            continue
        lines = sorted(set(_edge_call_lines(stub)))
        if len(lines) >= _CALL_LINES_CAP:
            continue  # the list holds the lowest lines only, so the stub may
                      # stand for calls it does not list: no line read here
                      # can show that none of them is open
        callee = _stub_callee_name(stub)
        stub_origin = set(stub.origin)
        answered: dict[int, Edge] = {}
        for line in lines:
            for resolved in site.get((stub.src, line, stub.edge_type), []):
                target = by_id[resolved.dst]
                key = name_key_of[target.language or ""]
                if key(target.name) != key(callee):
                    continue  # a different call that shares the line
                tokens = tokens_of[target.language or ""]
                if not ((set(resolved.origin) - stub_origin) & tokens):
                    continue  # not a second ANCHORED PRODUCER: the same producer's
                              # two calls on one line, or a linker's resolution of
                              # this very stub — a derivation, not an observation
                if not (stub_origin & tokens):
                    continue  # nor is the stub itself an anchored producer's edge
                answered[line] = resolved
                break
        if not answered:
            continue
        by = answered[min(answered)]
        if len(answered) == len(lines):
            _mark_superseded(stub, by, policy)
        else:
            parts.append(_split_off_answered_lines(stub, lines, sorted(answered), by, policy))
        demoted += 1
    edges.extend(parts)
    return demoted


def _mark_superseded(stub: "Edge", by: "Edge", policy: ArbitrationPolicy) -> None:
    """State on *stub* that *by* answered every call it stands for (§14)."""
    base = stub.rank_score if stub.rank_score is not None else stub.confidence
    stub.rank_score = base * policy.superseded_stub_rank_factor
    stub.meta = {
        **(stub.meta or {}),
        "superseded_by": by.id,
        "superseded_by_origin": list(by.origin),
    }


def _stand_for_lines(edge: "Edge", lines: "list[int]") -> None:
    """Make *edge* stand for *lines* (sorted, not empty) and no other call line.

    One line is written as ``edge.line`` alone: a single-site edge carries no
    ``call_lines`` key (``ir.deduplicate_edges``). The per-site ``_values``
    lists are left as they are. They are sets, not aligned with the lines, so
    a value cannot be taken out with its line; what stays says the sites
    differ, which every reader takes as "bind nothing here".
    """
    meta = {k: v for k, v in (edge.meta or {}).items() if k != "call_lines"}
    if len(lines) > 1:
        meta["call_lines"] = list(lines)
    edge.meta = meta
    edge.line = lines[0]


def _split_off_answered_lines(
    stub: "Edge", lines: "list[int]", answered: "list[int]", by: "Edge",
    policy: ArbitrationPolicy,
) -> "Edge":
    """Take the *answered* lines off *stub*, which stands for *lines*; return
    the marked record for them.

    The stub keeps its id, its open lines and its rank: for those lines it is
    still the only thing the map knows. The returned record is a copy that
    stands for the answered lines and carries the §14 mark. Its id hashes
    ``<edge_type>#answered``, the way a second edge with the same four facts
    is told apart elsewhere (:func:`_remint_moved_edge_ids`): the stub and
    the record can share a first line, and one id must not name both.
    """
    part = replace(stub)
    part.id = mint_edge_id(stub.src, stub.dst, f"{stub.edge_type}#answered", answered[0])
    _stand_for_lines(part, answered)
    _mark_superseded(part, by, policy)
    taken = set(answered)
    _stand_for_lines(stub, [ln for ln in lines if ln not in taken])
    return part


def retire_answered_stubs(
    symbols: "list[Symbol]", edges: "list[Edge]",
) -> "tuple[list[Edge], list[Symbol]]":
    """ADR-0057 §14.2: take the answered stubs out of *edges*, in place.

    A record marked by :func:`demote_superseded_stubs` stands only for calls
    another edge answered. Left in the edge list, every reader would have to
    know the mark, and one that did not would count the call twice, list it
    as a callee nobody could name, or let it reach every callable of its name.
    So the edge list holds open questions and answers, and the answered stubs
    are kept beside it.

    A placeholder node (``kind == "external_symbol"``) that only retired
    stubs pointed at goes too, out of *symbols*: no edge left would name it,
    and listed it would read as an external callable the repository uses.

    Returns ``(stubs, placeholders)``, each in its list's order. Nothing is
    dropped: the caller keeps both (``FinalizeContext.retired_stubs`` /
    ``retired_placeholders``, committed as the survey's ``superseded_stubs``).
    """
    stubs = [e for e in edges if not e.is_resolved and is_superseded_stub(e.meta)]
    if not stubs:
        return [], []
    gone = {id(e) for e in stubs}
    edges[:] = [e for e in edges if id(e) not in gone]
    used = {end for e in edges for end in (e.src, e.dst)}
    orphaned = {e.dst for e in stubs} - used
    placeholders = [s for s in symbols if s.kind == "external_symbol" and s.id in orphaned]
    if placeholders:
        out = {id(s) for s in placeholders}
        symbols[:] = [s for s in symbols if id(s) not in out]
    return stubs, placeholders


def _finalize_demote_superseded_stubs(ctx: FinalizeContext) -> None:
    """Sub-step 7a (ADR-0057 §14): see :func:`demote_superseded_stubs`."""
    demote_superseded_stubs(ctx.symbols, ctx.edges, policy=ctx.arbitration_policy)


def without_retired_placeholders(
    symbols: "list[Symbol]", ctx: FinalizeContext,
) -> "list[Symbol]":
    """*symbols* minus the placeholder nodes *ctx* retired, in order.

    For a caller that holds the nodes in a second list (the survey command
    keeps the unranked list beside the ranked one finalize is given): what it
    computes after finalize must be over the set that serializes.
    """
    if not ctx.retired_placeholders:
        return symbols
    gone = {id(s) for s in ctx.retired_placeholders}
    return [s for s in symbols if id(s) not in gone]


def _finalize_retire_answered_stubs(ctx: FinalizeContext) -> None:
    """Sub-step 7a2 (ADR-0057 §14.2): see :func:`retire_answered_stubs`.

    The one sub-step that changes set membership (R1). It only takes out: the
    stubs 7a marked, and the placeholder nodes nothing else uses. It runs
    before every later sub-step, so 7b to 10 see the set that serializes.
    """
    stubs, placeholders = retire_answered_stubs(ctx.symbols, ctx.edges)
    ctx.retired_stubs.extend(stubs)
    ctx.retired_placeholders.extend(placeholders)


def _finalize_stamp_external_owner_ancestors(ctx: FinalizeContext) -> None:
    """Sub-step 7d (WI-gabuv): see :func:`owner_ancestry.stamp_external_owner_ancestors`.

    After 7 because the stamp considers only edges the verdict calls unresolved;
    before 8 so the serialized edges carry it to every catalogue consumer.
    """
    stamp_external_owner_ancestors(ctx.symbols, ctx.edges)


def _rederive_confidence_from_verdict(edge: "Edge") -> None:
    """INV-fazim: re-derive ``evidence_derived`` confidence from the verdict above.

    ``Edge.create`` derives ``Edge.confidence`` from ``(evidence_type, is_resolved)``
    (ADR-0039) — at CONSTRUCTION time, against a value ADR-0037 ruling 1 declares
    advisory. ``Edge.create`` defaults ``is_resolved=True``, so every producer that
    does not pass the flag derives the RESOLVED base; when the loop above flips the
    flag for an external dst, the confidence must follow it to the unresolved base.
    The stale base is not one producer's or one language's defect, which is why it is
    corrected here, at the one place that knows the verdict, rather than at each
    analyzer's emit site.

    Two things are deliberately NOT touched. An explicit producer confidence keeps
    its value (ADR-0039: re-deriving it would replace a considered judgement with a
    table lookup). And ``rank_score`` is only re-mirrored while it still equals the
    old confidence — ruling 3 says it diverges once a producer relocates a ranking
    adjustment onto it, and clobbering that would silently discard the adjustment.

    A resolver-graded edge (ADR-0039 ruling 6, ``Edge.resolution_score``) is
    re-derived WITH its grade while it stays resolved, and loses the grade when
    the verdict makes it unresolved -- ruling 6: a grade on an unresolved edge is
    meaningless. A plain table lookup that ignored the grade would reset every
    graded bind to its pathway's base, so the interpolation would reach no
    published edge (WI-sakum).

    Idempotent: re-deriving from the same verdict yields the same value, so the
    sub-step is safe to re-enter.
    """
    if edge.confidence_source != CONFIDENCE_SOURCE_EVIDENCE_DERIVED:
        return
    from hypergumbo_core.confidence import derive_confidence, derive_resolved_confidence
    if not edge.is_resolved:
        edge.resolution_score = None
    derived: float | None = (
        derive_resolved_confidence(
            edge.evidence_type, edge.resolution_score, resolved_by=edge.resolved_by,
        )
        if edge.resolution_score is not None
        else derive_confidence(
            edge.evidence_type, is_resolved=edge.is_resolved, resolved_by=edge.resolved_by,
        )
    )
    if derived is None or derived == edge.confidence:
        return
    was_mirroring = edge.rank_score == edge.confidence
    edge.confidence = derived
    if was_mirroring:
        edge.rank_score = derived


def _finalize_compute_visibility(ctx: FinalizeContext) -> None:
    """INV-jusot: fold the per-symbol visibility signals into one canonical
    ``Symbol.visibility`` level and record the deciding signal, retiring the
    legacy ``meta['visibility']`` key.

    Single computation point: a language ``modifiers`` term wins over the
    legacy ``meta['visibility']`` term (Apex / Clojure), which wins over the
    Python leading-underscore name convention, which wins over the public
    default. The legacy ``meta['visibility']`` key is removed once folded — the
    typed field is its canonical home.

    Reconciliation with the two other visibility encodings:

    - ``is_exported`` — a public API cannot be non-public, so language
      visibility is a **necessary but not sufficient** condition:
      ``is_exported`` is set False for any non-public symbol (a non-public
      level is always a language signal's verdict, never the default, so
      this is an observation — INV-kubup), but is
      NOT set True merely because a symbol is language-public. (A pure
      ``is_exported = visibility=='public'`` alias would redefine
      ``is_exported`` from "public API member" to "language-public" and turn
      every public test function into an exported dead-code root. The
      `and`-with-visibility keeps ``is_exported``'s public-API-membership
      meaning and only resolves the real disagreement: a ``src/_foo`` symbol
      the path heuristic marked exported despite being private.) One
      exception: a symbol whose producer recorded ``meta["export_scope"]``
      keeps the flag it was given at a non-public level, because the producer
      observed an API the level does not describe (a Solidity library's
      ``internal`` function, ``export_scope == "library"``). The key keeps a
      flag and never sets one. The
      publishedness/test-penalty inputs remain on ``supply_chain``
      (``is_test_file`` / ``tier``).
    - ``modifiers`` — the visibility terms (held by the ``visibility`` field)
      are stripped, so ``modifiers`` keeps only non-visibility terms
      (``static`` / ``native`` / ``abstract`` / …).
    """
    for sym in ctx.symbols:
        meta = sym.meta if sym.meta is not None else {}
        level, signal = compute_visibility(
            modifiers=sym.modifiers,
            name=sym.name,
            language=sym.language,
            meta_visibility=meta.get("visibility"),
        )
        sym.visibility = level
        if sym.meta is None:
            sym.meta = {}
        sym.meta["visibility_signal"] = signal
        sym.meta.pop("visibility", None)
        # is_exported requires public visibility (necessary, not sufficient).
        # INV-kubup: this fills the field only when a language signal
        # decided the level — ``compute_visibility`` returns public for the
        # default, so a non-public level is always somebody's observation,
        # and "not public" settles public-API membership on its own. The
        # exception is a producer's own positive claim: it recorded WHERE the
        # symbol is exported to (``meta["export_scope"]``), which a level
        # cannot overrule.
        if level != VISIBILITY_PUBLIC and not meta.get("export_scope"):
            sym.is_exported = False
        # modifiers keeps only non-visibility terms.
        if sym.modifiers:
            sym.modifiers = [
                m for m in sym.modifiers if m not in VISIBILITY_MODIFIER_TERMS
            ]


def _reproducible_run_key(run: dict[str, Any]) -> tuple[str, str]:
    """Pass id, then the run's other content: an order no clock or uuid enters."""
    return run["pass"], json.dumps(
        {k: v for k, v in run.items() if k not in _VOLATILE_RUN_KEYS},
        sort_keys=True, default=str,
    )


def _finalize_reproducible_runs(ctx: FinalizeContext) -> None:
    """Sub-step 7e — ``survey --reproducible``: content-derived run ids, fixed clocks.

    A no-op without the flag. With it, every run's ``uuid:`` ``execution_id``
    becomes ``ir.deterministic_execution_id(pass, run_signature,
    repo_fingerprint)``, rewritten into every Symbol's and Edge's
    ``origin_run_id`` so the referential-integrity FK (sub-step 10) still
    resolves; ``started_at`` takes the fixed ``reproducible_timestamp()``,
    ``duration_ms`` is ``REPRODUCIBLE_DURATION_MS`` and ``cpu_ms`` is null
    (see ``reproducible``). Runs are then ordered by ``pass`` and the rest of
    their content, so sub-step 8's stable sort on the now-equal ``started_at``
    keeps a run order that no thread scheduling decides.

    Two runs whose pass, signature and repo fingerprint agree would share an
    id, and the FK would no longer say which made a node; the later ones in
    that order take ``-2``, ``-3`` suffixes. After sub-step 3 (the signature
    is final) and 4 (the fingerprint is stamped), and before 8 (commit) and
    10 (the FK check), which read the new ids.
    """
    if not ctx.reproducible:
        return
    fixed_time = reproducible_timestamp()
    ctx.analysis_runs.sort(key=_reproducible_run_key)
    renamed: dict[str, str] = {}
    seen: dict[str, int] = {}
    for run in ctx.analysis_runs:
        new_id = deterministic_execution_id(
            run["pass"], run["run_signature"],
            run.get("repo_fingerprint") or ctx.repo_fingerprint or None,
        )
        seen[new_id] = seen.get(new_id, 0) + 1
        if seen[new_id] > 1:
            new_id = f"{new_id}-{seen[new_id]}"
        renamed[run["execution_id"]] = new_id
        run["execution_id"] = new_id
        run["started_at"] = fixed_time
        run["duration_ms"] = REPRODUCIBLE_DURATION_MS
        run["cpu_ms"] = None
    for sym in ctx.symbols:
        sym.origin_run_id = renamed.get(sym.origin_run_id, sym.origin_run_id)
    for edge in ctx.edges:
        edge.origin_run_id = renamed.get(edge.origin_run_id, edge.origin_run_id)


def _finalize_commit_dicts(ctx: FinalizeContext) -> None:
    """Sub-step 8 — commit the reconciled IR into behavior_map as one view."""
    # Serialize analysis_runs in a documented, deterministic order — ascending
    # started_at, ties broken by pass id — rather than the accidental
    # pass-completion order, so the array has a stable ordering contract
    # (WI-haguz). Sort in place so behavior_map["analysis_runs"] stays the same
    # list object as ctx.analysis_runs (an identity other sub-steps and tests
    # rely on).
    ctx.analysis_runs.sort(key=lambda r: (r.get("started_at") or "", r.get("pass") or ""))
    ctx.behavior_map["analysis_runs"] = ctx.analysis_runs
    # Records shown as their dicts, made when read (record_dicts): the dict form
    # of the whole map is never held beside the objects.
    ctx.behavior_map["nodes"] = RecordDicts(ctx.symbols)
    ctx.behavior_map["edges"] = RecordDicts(ctx.edges)
    # ADR-0057 §14.2: the stubs another edge answered, and the placeholder
    # nodes only they used. Kept, and kept apart: ``edges`` holds open
    # questions and answers only.
    ctx.behavior_map["superseded_stubs"] = {
        "edges": RecordDicts(ctx.retired_stubs),
        "nodes": RecordDicts(ctx.retired_placeholders),
    }
    # INV-jahuf: each disjunctive module slot the edges name by handle, stored
    # once, so a re-read survey expands it as this run did.
    ctx.behavior_map["module_sets"] = module_sets_for(
        ref.module_path for e in ctx.edges
        if (ref := getattr(e, "dst_ref", None)) is not None
    )
    ctx.behavior_map["usage_contexts"] = [uc.to_dict() for uc in ctx.usage_contexts]


def _finalize_referential_integrity(ctx: FinalizeContext) -> None:
    """Sub-step 10 — validate the emitted substrate (§7). STRUCTURALLY LAST (R3).

    Runs the full ``validate_ir`` aggregator (axis/writer-contract/cross-field/verdict/
    id-format/stable-id/round-trip, the ADR-0037 is_resolved<->dst FK, the
    origin_run_id->analysis_runs FK, and the dangling src/dst endpoint-closure predicate,
    WI-mujor). Lives in its structurally-last home so it sees exactly the substrate that
    serializes.
    """
    ctx.violations.extend(validate_ir(ctx.symbols, ctx.edges, ctx.analysis_runs))


def _violation_sort_key(v: ValidationViolation) -> tuple[str, str, str, str, str]:
    """Total, deterministic order for validation violations (ADR-0043 §6 determinism).

    Sorting before the report is built makes the emitted ``validation_report.violations``
    array independent of symbol-iteration order (e.g. ranked vs analyzer-append), so two
    runs of the same commit serialize the array identically.
    """
    return (
        v.validator_class,
        v.severity,
        v.field_name or "",
        v.record_id or "",
        v.message,
    )


def _freeze(ctx: FinalizeContext) -> FinalizedMap:
    """Build the immutable reconciled handle from the committed behavior_map."""
    return FinalizedMap(
        behavior_map=ctx.behavior_map,
        nodes=ctx.behavior_map.get("nodes", ()),
        edges=ctx.behavior_map.get("edges", ()),
        repo_fingerprint=ctx.repo_fingerprint,
        validation_report=ctx.behavior_map.get("validation_report", {}),
    )


def _prune_grammars_to_used(
    analysis_runs: list[dict[str, Any]], seed: dict[str, str]
) -> dict[str, str]:
    """Return only the grammar dists actually exercised by node-producing passes.

    Keyed by dist name (dash form). ``analysis_runs`` are ``AnalysisRun.to_dict()``
    dicts; ``_extend_toolchain`` (analyze/base.py) stamps a tree-sitter analyzer's
    run with ``toolchain.grammar_module`` (``tree_sitter_go`` for a standalone
    grammar, or ``language_pack:<lang>`` for a pack-backed one) and, for standalone
    grammars, ``toolchain.grammar_version``. A run is "used" iff it emitted >=1 node.
    ast-based analyzers (python) and synthesis / linker passes carry no
    ``grammar_module`` and contribute nothing (WI-fonod: no grammar is captured for
    a language that produced zero nodes). Pack-backed grammars surface as distinct
    ``tree-sitter-language-pack:<lang>`` entries (WI-givad) at the shared pack dist
    version (the pack exposes no per-grammar version), taken from ``seed`` — the
    init-time all-installed capture. Standalone grammars carry their own toolchain
    version, falling back to the seed's dist version. Pure (no ctx / IO) for testing.
    """
    pack_version = seed.get("tree-sitter-language-pack")
    used: dict[str, str] = {}
    for run in analysis_runs:
        if run.get("nodes_emitted", 0) <= 0:
            continue
        grammar_module = run.get("toolchain", {}).get("grammar_module")
        if not grammar_module:
            continue
        if grammar_module.startswith("language_pack:"):
            lang = grammar_module.split(":", 1)[1]
            if pack_version is not None:
                used[f"tree-sitter-language-pack:{lang}"] = pack_version
        else:
            dist = grammar_module.replace("_", "-")
            version = run.get("toolchain", {}).get("grammar_version") or seed.get(dist)
            if version is not None:
                used[dist] = version
    return dict(sorted(used.items()))


def _finalize_prune_repro_grammars(ctx: FinalizeContext) -> None:
    """WI-fonod / WI-givad: replace ``reproducibility_context.captured.grammars`` —
    seeded at map-init by ``build_reproducibility_context`` with EVERY installed
    ``tree-sitter-*`` dist, before any node exists — with only the grammars whose
    analyzer pass actually emitted nodes. Runs at the ADR-0043 finalize chokepoint,
    after nodes are final. When no grammar was used (e.g. a python-only repo, whose
    ``ast`` analyzer needs no tree-sitter grammar) the key is dropped, matching the
    builder's "present only when non-empty" convention. ``_detect_tree_sitter_versions``
    stays unscoped for ``analyzer_identity`` (cache correctness / INV-nofof).
    """
    captured = ctx.behavior_map.get("reproducibility_context", {}).get("captured", {})
    seed = captured.get("grammars")
    if not seed:
        return
    used = _prune_grammars_to_used(ctx.analysis_runs, seed)
    if used:
        captured["grammars"] = used
    else:
        captured.pop("grammars", None)


def finalize(ctx: FinalizeContext) -> FinalizedMap:
    """ADR-0043 §6 single pre-serialization reconcile point. Body IS the order contract."""
    ctx.violations.clear()
    _finalize_re_relativize(ctx)            # 1  re-relativize backstop (§2)
    _finalize_stamp_run_lifecycle(ctx)      # 2  pass_version backfill (WI-mipul)
    _finalize_recompute_run_signature(ctx)  # 3  META-hufaz (R2: after 2)
    _finalize_repo_fingerprint(ctx)         # 4  repo_fingerprint stamp
    _finalize_skipped_into_limits(ctx)      # 6  skipped → limits
    _finalize_demote_receiver_blind_magnets(ctx)  # 6c INV-fahub magnet demote (before 7)
    _finalize_edge_resolution(ctx)          # 7  edge-resolution verdict (ADR-0037; before 8)
    _finalize_demote_superseded_stubs(ctx)  # 7a same-site stub demotion (ADR-0057 §14; after 7)
    _finalize_retire_answered_stubs(ctx)    # 7a2 answered stubs leave the edge list (§14.2; after 7a)
    _finalize_compute_visibility(ctx)       # 7b visibility fold (INV-jusot; before 8)
    _finalize_prune_repro_grammars(ctx)     # 7c repro grammars → used-only (WI-fonod/WI-givad; before 8)
    _finalize_stamp_external_owner_ancestors(ctx)  # 7d inherited-owner stamp (WI-gabuv; after 7, before 8)
    _finalize_reproducible_runs(ctx)        # 7e --reproducible run ids + fixed clocks (after 3/4, before 8)
    _finalize_commit_dicts(ctx)             # 8  commit reconciled view
    _finalize_referential_integrity(ctx)    # 10 validate_ir — LAST (R3)
    ctx.violations.sort(key=_violation_sort_key)  # §6 determinism: stable serialized order
    ctx.behavior_map["validation_report"] = build_validation_report(
        ctx.violations,
        stable_id_stats=compute_stable_id_stats(ctx.symbols),
        name_slot_stats=compute_name_slot_stats(ctx.symbols),
    )
    return _freeze(ctx)
