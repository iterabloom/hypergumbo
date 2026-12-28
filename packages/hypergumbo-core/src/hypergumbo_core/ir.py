# SPDX-License-Identifier: AGPL-3.0-or-later
"""Internal Representation (IR) for code analysis.

Parsers emit Symbol and Edge objects to this IR layer. The IR is then
compiled to output views (e.g., behavior_map JSON).

Key IR Classes
--------------
- **Span**: Source location with line/column info
- **AnalysisRun**: Provenance for an analysis pass execution. Its
  run_signature and repo_fingerprint are external provenance / PROV-DM
  fields: hypergumbo never reads them back to key or invalidate a cache,
  and ``survey --reproducible`` reads them to derive ``execution_id``. The
  provenance group is four fields, not two: ``config_fingerprint`` and
  ``pass_version`` sit alongside the run identifiers and participate in the
  same cache-key question. It also carries per-pass productivity counters
  (``nodes_emitted`` / ``edges_emitted``), ``non_id_edge_endpoints`` (how
  many of the pass's edge endpoints are not node ids; ``None`` when nobody
  checked) and, for a pass that emitted
  nothing, ``silence_reason`` (``unreported`` when the pass did not say why;
  empty when it emitted output). Its timing is two fields: ``duration_ms``
  is WALL time, which overlaps and inflates with contention because passes
  run in thread pools, and ``cpu_ms`` is the CPU of the thread that ran the
  pass, i.e. its own cost (``None`` when unmeasured; see ``pass_clock``).
- **Symbol**: Code elements (functions, classes) with location and identity
  hashes (stable_id, shape_id, fingerprint). The ``quality`` field is
  declared-but-empty — it has no producer (INV-nuzal) and is omitted from
  serialization when ``None``. ``is_exported`` is ``Optional[bool]``: True
  or False when a producer measured public-API membership, ``None`` when
  nobody looked (INV-kubup). ``visibility`` is the one canonical visibility
  level, ``None`` until ``finalize`` computes it (INV-jusot).
- **Edge**: Relationships between symbols with confidence, evidence tracking,
  and edge_key for deduplication across passes. ``confidence_source`` names
  what produced the number and ``rank_score`` carries the ranking weight
  (ADR-0039 rulings 2 and 3); the ``confidence_source`` value
  ``corroborated`` marks an edge the ADR-0057 merge pass folded from two
  producers' distinct inference pathways, whose confidence is the declared
  corroboration level. Edges carry a structured
  ``dst_ref: Optional[ExternalRef]`` sibling alongside the legacy ``dst``
  colon-encoded id; ``callee_name_of`` reads the callee name from
  ``meta["callee_name"]``, then ``dst_ref.name``, then the span-anchored
  ``symbol_name_slot`` parse of ``dst``.
- **Edge construction**: ``Edge.create`` derives ``confidence`` from the
  evidence registry (``derive_confidence(evidence_type, is_resolved=...)``)
  when no explicit value is passed, falling back to 0.85 on an unseeded
  pathway. Given ``resolution_score`` it interpolates inside the pathway's
  band instead (ADR-0039 ruling 6), and raises ``ValueError`` if that is
  combined with ``confidence=`` or ``is_resolved=False``. It then stamps
  ``confidence_source`` and stamps ``evidence_lang`` from the src id's
  language slot when that slot is a catalog language. ``__post_init__``
  raises ``ValueError`` on an empty ``origin`` or ``origin_run_id``;
  ``from_dict`` substitutes ``LEGACY_DESERIALIZED_SENTINEL`` for a missing
  value so legacy artifacts still load.
- **attribution / alternatives** (on Symbol and Edge): the ADR-0057 §6
  provenance slot, set only by the merge pass on a record folded from two
  producers. ``attribution`` maps a field to the pass IDs whose value the
  scalar carries; ``alternatives`` holds the contested values the scalar does
  not carry. Both are ``None`` and omitted from the dict form on
  single-producer records, so a one-backend artifact is unchanged.
- **ExternalRef**: Frozen ``(lang, module_path, name)`` triple naming a
  call target outside the producer's translation unit. Aliased imports
  bind ``name`` to the imported symbol, not the local alias.
- **UsageContext**: A context that gives a symbol semantic meaning through
  how it is USED — ``kind`` is one of ``call`` / ``export`` / ``library_export`` /
  ``macro``. It is matched by the YAML framework-pattern system and is not an
  edge annotation.

Helpers
-------
- **Edge identity and dedup**: ``mint_edge_id`` derives an edge id from
  ``(src, dst, edge_type, line)``. ``deduplicate_edges`` collapses edges
  sharing an ``edge_key`` (line-insensitive) to one per relationship; the
  survivor's ``meta["call_lines"]`` records the union of the collapsed call
  sites, and a single-site edge carries no such key. Keys the registry
  declares per-call-site (``axis_meta_keys.per_call_site_keys``: ``io_mode``,
  ``io_target_kind``, ``redirect_target``, ...) are folded by
  ``_absorb_call_site``: the singular key survives only if every site agreed;
  otherwise it is removed and ``meta["<key>_values"]`` lists the distinct
  values, with ``None`` standing for a site that carried no value (INV-vukiv,
  INV-rajak). ``Edge.resolved_by`` is per call site too and is a field: the
  same rule runs with the field in the singular key's place, and the
  companion ``meta["resolved_by_values"]`` is where disagreeing sites go.
- **Symbol-id parsing**: ``symbol_path_slot`` / ``symbol_name_slot`` are the
  shared parses of ``{lang}:{path}:{span}:{name}:{kind}`` ids, anchored on
  the span so a colon-bearing path slot (``std::fs``, ``dart:io``) parses
  correctly. ``validate_symbol_id_format`` checks an id against the
  file-path and module-hint shapes and rejects a ``0-0``-span id whose
  qualifier is a stringified file path.
- **Boundary nodes**: ``create_boundary_nodes`` mints synthetic boundary
  Symbols (with ``stable_id`` / ``display_label``) for dangling edge
  endpoints and returns an id remap; ``apply_external_id_remap`` rewrites
  edges onto the canonical boundary ids, collapsing edges that now coincide
  while unioning their ``referring_paths`` and ``call_lines`` and applying
  the same per-call-site fold. C and C++ calls are the exception: their
  module slot lists the headers the calling file can see, so an external
  reached only by such calls is one node per (language, name), and two such
  edges that stated different headers stay separate while sharing one
  ``edge_key``. ``target_module_slot`` reads the module an edge names, from
  ``dst_ref`` first and from the id when the ref is absent or states none.
- **Other helpers**: ``new_execution_id`` (where a run's uuid id is
  minted) and ``deterministic_execution_id`` (the ``sha256:`` id that
  ``survey --reproducible`` writes in its place), ``callee_name_of``, ``stated_module_of``,
  ``is_external_boundary``, ``sanitize_id_name_segment``,
  ``format_legacy_dst``, ``make_pass_id`` / ``compute_pass_version`` /
  ``compute_config_fingerprint``, and the ``VALID_ACCESS_MODES`` /
  ``VALID_DATA_DIRECTIONS`` / ``VALID_CONFIDENCE_SOURCES`` vocabularies.

Provenance Fields
-----------------
- execution_id: Unique per run (``uuid:``); under ``survey --reproducible``
  a ``sha256:`` digest of pass, run_signature and repo_fingerprint, so the
  same tree gives the same id (``deterministic_execution_id``).
- run_signature: Deterministic hash of (pass_id, version, config_fingerprint,
  toolchain). Serialized as provenance only; not read back to key a cache.
- repo_fingerprint: Content hash of the analyzed tree (plus HEAD when .git
  exists), serialized ``hgrepofp<N>:<64hex>``. Not read back to key a
  cache; the results cache recomputes the same digest
  (compute_repo_fingerprint, truncated to 16 hex) as its state_hash path
  segment, alongside analyzer_identity.

``run_signature``, ``config_fingerprint`` and ``pass_version`` keep the
``sha256:`` prefix: each is a content digest of its inputs, named by its field,
with no scheme of its own (ADR-0035 §"Value labels"). Identity values carry a
scheme label instead (``StableId`` below). ``StableId``, ``ShapeId``,
``RepoFingerprint`` and ``NodeId`` are ``NewType``s over ``str``: they have no
effect at run time, but mypy refuses a plain ``str`` in their slots, so each
is wrapped only where it is minted. ``NodeId`` types ``Symbol.id`` and
``Edge.src`` (``Edge.dst`` stays ``str``); ``read_node_id`` is the one
boundary that turns a ``str`` already holding a node id into one, and
``relativize_node_id`` is finalize's one sanctioned rewrite of one.
"""
import functools
import hashlib
import inspect
import json
import platform
import sys
import types
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import (
    Any, Callable, Dict, Final, Iterable, List, Literal, Mapping, NewType, Optional, Sequence,
)

from . import __version__
from .axis_meta_keys import call_family_edge_types, per_call_site_keys
from .resolved_by import RESOLVED_BY_KEY, RESOLVED_BY_VALUES_KEY, require_declared
from .identity_schemes import STABLE_ID_PREFIX
from .forked_workers import before_fork

StableId = NewType("StableId", str)
"""A ``Symbol.stable_id`` value (ADR-0035): ``hgstableid<N>:<16hex>``, or
``hgscipid<N>:<16hex>`` from the rust-analyzer (SCIP) arm.

The identifier NewTypes (WI-tapak). Each is a plain ``str`` at run time:
``StableId(x)`` returns ``x`` itself, so no value, hash or output byte
depends on them. To mypy each is a distinct subtype of ``str``: a plain
``str`` reaching a ``StableId`` slot is an error, while reading one as a
``str`` (f-strings, ``.split``, JSON) needs nothing. A value is wrapped
ONCE, where it is minted (the hash-and-prefix site), and every function
that only passes it on takes and returns the NewType, so the type
checker, not a grep, finds a hand-built id. The minting sites:
``_short_sha256`` (analyze/base.py) for every tree-sitter stable id,
``mint_scip_stable_id`` (analyze/base.py) for every SCIP-arm stable id,
``_canonical_external_stable_id`` (this module) for external
stand-ins; ``mint_shape_id`` (analyze/base.py) for every shape id;
``compute_repo_fingerprint_field`` (repo_fingerprint.py) for the repo
fingerprint. Values read back from JSON arrive as ``Any`` and are
assignable without a wrap.
"""

ShapeId = NewType("ShapeId", str)
"""A ``Symbol.shape_id`` value (spec §6): ``hgshapeid<N>:<16hex>``. See StableId."""

RepoFingerprint = NewType("RepoFingerprint", str)
"""An ``AnalysisRun.repo_fingerprint`` value: ``hgrepofp<N>:<64hex>``. See StableId."""

NodeId = NewType("NodeId", str)
"""A node id: ``{lang}:{path}:{start}-{end}:{name}:{kind}`` (ADR-0036).

Types ``Symbol.id``, ``UsageContext.symbol_ref``, ``DataModel.symbol_id``,
``Edge.src`` (and ``Edge.create``'s ``src``) and ``IoChain.io_edge_src``.
Minted (the one ``NodeId(...)`` call each) only by the factories:
``make_symbol_id``, ``make_file_id`` and ``make_module_import_dst``
(analyze/base.py) and ``_canonical_external_id`` (this module);
``make_manifest_target_dst`` and ``make_doc_symbol_ids`` return a
``make_file_id`` / ``make_symbol_id`` value. A value that already IS a node
id but reaches the code as a plain ``str`` (an edge endpoint, a CLI argument,
a key read out of text) becomes one through :func:`read_node_id`, the single
boundary, never through a cast; :func:`relativize_node_id` is finalize's
rewrite of one. Producers whose pre-existing hand-built id differs from what
a factory would emit keep their text and wrap it at the site;
``test_id_newtypes.py`` lists each one and why. See StableId for what a
NewType does and does not change.

``Edge.dst`` stays ``str``. A dst is a node id OR an unresolved reference
that finalize turns into a boundary node, and dozens of producers write
references that are not in the node-id grammar. A src is a node id at every
producer site, so mypy refuses a hand-built one (WI-gisun): latex, nix,
robot, gleam, odin, v and pony wrote a file reference outside the grammar at
eleven sites until each drew it from ``make_file_id``; the SCIP edge
builders passed a raw SCIP symbol through when no resolver was given until
the resolver became required (WI-tatop), and the scip-python translator
started an edge at an external stand-in when a Definition had no Symbol
until a source could only resolve in-repo (``scip.resolve.NodeResolver``).
``Edge``'s field types are pinned by ``tests/test_rct_public_api_pinned.py``
for the RCT variants; ``src`` being a NewType over ``str`` leaves every
value they see a plain ``str``.
"""


def read_node_id(value: str) -> NodeId:
    """The one boundary that turns a ``str`` holding a node id into a ``NodeId``.

    For a value that already IS a node id and reaches the code as a ``str``:
    an ``Edge.dst`` (typed ``str``, see NodeId) that names a node, an id a
    user passed on the command line, an id parsed out of text. It checks
    nothing and changes nothing (a NewType is the identity at run time); it
    exists so the places where an id enters the typed world are one name a
    reader can grep, and so a hand-built id cannot hide behind it unnoticed:
    its call sites are listed in ``test_id_newtypes.py``. Values loaded from
    JSON arrive as ``Any`` and need no call.
    """
    return NodeId(value)


def relativize_node_id(node_id: NodeId, prefix: str) -> NodeId:
    """*node_id* with every occurrence of the absolute *prefix* removed.

    Finalize's path normalisation: an analyzer handed absolute paths mints
    ids whose path slot starts with the repo root, and the published map
    carries repo-relative ids. The id is rewritten, not minted, so this sits
    beside the factories as the one sanctioned rewrite of a ``NodeId``.
    """
    return NodeId(node_id.replace(prefix, ""))

VALID_ACCESS_MODES: frozenset[str] = frozenset({"read", "write", "mutate", "delete"})
"""ADR-0015 access mode vocabulary for dataflow edges.

- read: observe value without changing it
- write: replace value entirely
- mutate: modify in place (implies read + write; ordering matters)
- delete: remove binding/key/entry (can cause subsequent reads to fail)
"""

VALID_DATA_DIRECTIONS: frozenset[str] = frozenset({
    "src_to_dst", "dst_to_src", "bidirectional",
})
"""ADR-0038 ruling 3 dataflow-DIRECTION vocabulary for ``Edge.meta['data_direction']``.

The way data moves across a cross-boundary edge — a SEPARATE axis from
``access_mode`` (how src touches dst's state). This is the post-eviction home of
the FFI-bridge / protocol-linker direction semantic that ``access_mode="write"``
+ ``dest_access_mode="read"`` used to smuggle (the cgo docstring said it
outright — "Go caller passes data to C"). ``dest_access_mode`` is removed.

- src_to_dst: data flows from the edge source to the destination (the common
  bridge case — caller passes args to the native/remote callee)
- dst_to_src: data flows back from destination to source
- bidirectional: data flows both ways
"""

CONFIDENCE_SOURCE_EVIDENCE_DERIVED: Final[str] = "evidence_derived"
CONFIDENCE_SOURCE_EMITTER_CONSTANT: Final[str] = "emitter_constant"
CONFIDENCE_SOURCE_CORROBORATED: Final[str] = "corroborated"

VALID_CONFIDENCE_SOURCES: frozenset[str] = frozenset({
    CONFIDENCE_SOURCE_EVIDENCE_DERIVED,
    CONFIDENCE_SOURCE_EMITTER_CONSTANT,
    CONFIDENCE_SOURCE_CORROBORATED,
})
"""ADR-0039 ruling 2 provenance discriminator for ``Edge.confidence_source``.

Names *how* the published ``confidence`` value was produced, so the migration
off hardcoded per-emitter constants (ADR-0039 ruling 1) onto the evidence
derivation layer is machine-readable rather than an audit:

- evidence_derived: the value came through ``confidence.derive_confidence``
  (the ``EvidenceTypeSpec.base_confidence`` registry seed for the edge's
  ``evidence_type``). The honest, target state.
- emitter_constant: a hardcoded producer constant (the legacy state of the
  ~566 ``confidence=`` call sites, and the last-resort 0.85 fallback for an
  unseeded pathway). A legal, declared transitional state.
- (``composite`` -- ``confidence`` still fusing a ranking adjustment ruling 3
  relocates to ``rank_score`` -- was the fourth value, transitional by
  ADR-0039's own wording. No producer ever stamped it, and it was deleted
  (WI-daruz).)
- corroborated: two producers reached this edge by DISTINCT inference
  pathways (ADR-0057 §13 — the merge pass folded, say, a tree-sitter
  ``ast_call_direct`` edge and a SCIP ``scip_occurrence_ref`` edge for one
  ``(src, dst, edge_type)``), so ``confidence`` is the declared corroboration
  level (``merge_producers.CORROBORATED_CONFIDENCE``, 0.95), not either
  producer's value — never ``max`` (which would launder an emitter constant
  into evidence) and never noisy-OR (the producers read the same source
  text). Both originals are preserved in ``alternatives["confidence"]``. The
  same pathway seen twice is not new evidence and keeps the incumbent's
  value under ``emitter_constant`` / ``evidence_derived``.

The constants above are what every reader and writer compares against, so
the four modules that branch on the value (``finalize``, ``confidence``,
``backend_agreement``, ``spec_validator``) and the two that write it
(``Edge.create``, ``merge_producers``) cannot spell it differently.

Re-evaluation trigger (ADR-0024 bounded-enum discipline), re-written by
WI-daruz because its second leg ("a consumer needs to filter edges by source
programmatically across the codebase") had already fired -- four modules
branch on it -- and was answered by the constants rather than by promotion:
promote to a heavyweight registry-backed axis when a value needs per-value
METADATA a consumer reads (a confidence floor, a headline rule, a display
label), which a bare string constant cannot carry. ``test_confidence_source_
constants`` fails if a module compares against a bare literal again.
"""

PASS_VERSION: str = __version__
"""Canonical pass version derived from the package version.

All analyzers and linkers use this as their version string, ensuring
cache signatures correctly invalidate on release.  Single source of truth.
"""

LEGACY_DESERIALIZED_SENTINEL: str = "<legacy-deserialized>"
"""WI-higap deserialization sentinel.

``Edge.__post_init__`` hard-raises on empty ``origin`` / ``origin_run_id``,
which protects fresh-construction paths from silently dropping provenance.
But legacy behavior-map JSON predating WI-higap producer fixes carries empty
strings for these fields on the 67 production sites that hadn't yet been
migrated. ``Edge.from_dict`` swaps in this sentinel during deserialization
so loading old artifacts off disk (caches, ``hypergumbo explain``, sketch
comparisons) doesn't crash.

A property test asserts that production hypergumbo runs never emit this
sentinel — it surfaces only when reading older data, never on the
producer side.
"""


def make_pass_id(name: str) -> str:
    """Return the canonical pass ID for an analyzer or linker.

    Analyzers: ``make_pass_id("go")`` → ``"go"``
    Linkers:   ``make_pass_id("containment-linker")`` → ``"containment-linker"``

    The pass ID is a stable opaque name (the registration ``name``
    argument) with no version suffix (INV-morag); versioning lives in
    :data:`AnalysisRun.pass_version` (a code-hash via
    :func:`compute_pass_version`); backend identity lives in
    :data:`RegisteredAnalyzer.backend` / :data:`RegisteredLinker.backend`;
    display labels live in ``pass_label``. ``make_pass_id`` is preserved
    as the canonical accessor so any future format change has one
    well-known migration point.
    """
    return name


def compute_pass_version(target: types.ModuleType | Callable[..., Any]) -> str:
    """Compute a stable per-pass version derived from the pass module source.

    Args:
        target: A module or a callable whose module is hashed. When given a
                callable, the callable's defining module is hashed (so
                hashing a registration site's analyzer function yields the
                same result as hashing the module that defines it).

    Returns:
        A string of the form ``"sha256:<64 hex chars>"`` that changes
        whenever the pass module's source code changes, and does NOT change
        when unrelated package code (e.g., a sibling analyzer in a different
        module, or a docstring edit elsewhere) is bumped.

    Rationale (history: INV-morag):
        A version tied to the package release bumps whether or not the
        pass logic changed, so caches and reproducibility comparisons
        cannot tell "this analyzer's behavior changed" from "this
        analyzer's package version bumped." Hashing the module source
        gives a signal that changes when the pass's own code does.

        The hash covers the whole module, not just the registered function:
        most analyzers depend on helper functions and module-level
        constants in the same file, and hashing only the registered function
        would miss changes to those helpers, producing stale cache hits.
        Cross-module helper changes (e.g., to ``analyze.base``) are still
        missed — those are covered by the surrounding package version,
        which lives in ``AnalysisRun.version``.
    """
    if inspect.ismodule(target):
        module = target
    else:
        module = inspect.getmodule(target)
        if module is None:  # pragma: no cover — defensive
            raise ValueError(  # pragma: no cover
                f"Cannot resolve module for {target!r} — pass_version "
                "requires a module-bound callable."
            )
    source = inspect.getsource(module)
    return "sha256:" + hashlib.sha256(source.encode("utf-8")).hexdigest()


@dataclass(slots=True)
class Span:
    """Source code location with line and column info."""

    start_line: int
    end_line: int
    start_col: int
    end_col: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "start_line": self.start_line,
            "end_line": self.end_line,
            "start_col": self.start_col,
            "end_col": self.end_col,
        }

    def encloses(self, other: "Span") -> bool:
        """Whether ``other``'s lines lie within this span's (line granularity).

        The one containment test for "which declaration holds this one" --
        position, never name (INV-mozas). Callers choosing among several
        enclosers take the tightest (smallest ``end_line - start_line``).
        """
        return self.start_line <= other.start_line and self.end_line >= other.end_line

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Span":
        return cls(
            start_line=d.get("start_line", 0),
            end_line=d.get("end_line", 0),
            start_col=d.get("start_col", 0),
            end_col=d.get("end_col", 0),
        )


def _compute_run_signature(
    pass_id: str, version: str, config_fingerprint: str, toolchain: Dict[str, str]
) -> str:
    """Compute deterministic run_signature from pass configuration."""
    data = f"{pass_id}:{version}:{config_fingerprint}:{toolchain.get('name', '')}:{toolchain.get('version', '')}"
    return f"sha256:{hashlib.sha256(data.encode()).hexdigest()[:16]}"


def _get_python_toolchain() -> Dict[str, str]:
    """Get current Python runtime info for toolchain field."""
    return {
        "name": "python",
        "version": platform.python_version(),
    }


def _default_config_fingerprint() -> str:
    """Return default config fingerprint (empty config)."""
    return f"sha256:{hashlib.sha256(b'{}').hexdigest()[:16]}"


def compute_config_fingerprint(config: Dict[str, Any]) -> str:
    """Derive a ``sha256:<16hex>`` config_fingerprint from a producer's
    identity dict.

    This is the single hashing primitive shared by every producer that
    stamps ``AnalysisRun.config_fingerprint`` — tree-sitter analyzers
    (``TreeSitterAnalyzer._stamp_config_fingerprint`` via
    ``_get_config_dict``), the orchestrator chokepoint for override-analyze
    and function-registered analyzers, the linker registry
    (``_stamp_config_fingerprint``), and the boundary / file-symbol /
    enclosure synthesis passes. Keys are sorted for determinism and the
    digest truncated to 16 hex chars, mirroring ``_compute_run_signature``.

    NOTE: despite the ``config`` name, the
    production producers all key this on PRODUCER IDENTITY (analyzer/linker
    class + grammar + static file globs, or the pass_id for synthesis
    passes), NOT on the run-time effective CLI config. It exists to make
    distinct passes carry distinct cache-keying fingerprints; it does not
    (yet) distinguish two runs of the *same* pass under different runtime
    flags. See ``AnalysisRun.config_fingerprint``'s field note (history:
    INV-lidul).
    """
    payload = json.dumps(config, sort_keys=True, default=str)
    return f"sha256:{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:16]}"


def new_execution_id() -> str:
    """A fresh ``AnalysisRun.execution_id``: ``uuid:`` and a UUID v4.

    The one place a producer's run id is minted (the spec's form for it:
    ``uuid:`` for a UUID v4, ``sha256:`` for a deterministic hash, which only
    finalize writes, from :func:`deterministic_execution_id`, under
    ``survey --reproducible``). ``AnalysisRun.create``
    calls it, and so must every producer that builds its run by hand: a
    producer that spells the f-string itself drifts from the form (a bare
    UUID, or a constant string for a skipped run).
    ``test_execution_id_minting`` fails on a ``uuid4()`` or a literal
    ``execution_id=`` anywhere else.
    """
    return f"uuid:{uuid.uuid4()}"


def deterministic_execution_id(
    pass_id: str, run_signature: str, repo_fingerprint: Optional[str],
) -> str:
    """A content-derived ``AnalysisRun.execution_id``: ``sha256:`` and 16 hex.

    The run id a ``survey --reproducible`` writes in place of
    :func:`new_execution_id`'s uuid (``finalize._finalize_reproducible_runs``;
    see ``reproducible``). It digests what the run IS (its pass, its final
    ``run_signature`` and the ``repo_fingerprint`` of the tree it read) and
    never when it ran, so the same tree gives the same id on every run. The
    spec's form for a deterministic run id is ``sha256:``.
    """
    payload = json.dumps(
        [pass_id, run_signature, repo_fingerprint], separators=(",", ":"),
    )
    return f"sha256:{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:16]}"


@dataclass
class AnalysisRun:
    """Provenance tracking for an analysis pass execution.

    Tracks which pass ran, when, and what it analyzed. Includes
    provenance fields external tools may use for cache keying
    (run_signature, repo_fingerprint) and runtime info (toolchain).

    Readership note: hypergumbo never reads ``run_signature``,
    ``repo_fingerprint``, ``config_fingerprint`` or ``pass_version`` back
    to key a cache. They are computed and serialized for EXTERNAL
    cache-keying / PROV-DM tooling. Finalize recomputes ``run_signature``,
    and under ``survey --reproducible`` digests it with
    ``repo_fingerprint`` into the run's id
    (:func:`deterministic_execution_id`). By contrast ``execution_id``
    and the ``origin_run_id`` FK on Symbol/Edge ARE load-bearing
    internally (spec-validator referential-integrity).
    """

    execution_id: str  # axis: identity
    pass_id: str  # axis: pass-id
    version: str  # axis: identity
    run_signature: str = ""  # axis: identity
    repo_fingerprint: Optional[RepoFingerprint] = None  # axis: identity
    toolchain: Dict[str, str] = field(default_factory=dict)
    # PRODUCER-IDENTITY fingerprint, NOT runtime CLI config (INV-lidul).
    # Every production producer keys this on its
    # own identity — analyzer/linker class + grammar + static file globs, or
    # the pass_id for synthesis passes — via compute_config_fingerprint, so
    # distinct passes carry distinct cache-keying fingerprints. It does NOT
    # currently distinguish two runs of the same pass under different runtime
    # flags (e.g. --include-docs); that residual collision is tracked
    # separately and would require wiring CLI flags into the digest.
    config_fingerprint: str = ""  # axis: identity
    files_analyzed: int = 0
    files_skipped: int = 0
    skipped_passes: List[Dict[str, str]] = field(default_factory=list)
    failed_files: List[Dict[str, str]] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    started_at: str = ""  # axis: free-text — ISO-8601 UTC timestamp; consumers display, never branch on the value.
    # WALL-clock time of this pass, measured in its worker (WI-nuvam) over the
    # same span as ``cpu_ms`` wherever the orchestrator stamps it. Passes
    # run concurrently -- analyzers in one thread pool, linkers in one pool
    # per priority cohort -- so these figures OVERLAP (they do not sum to the
    # survey's wall time) and one INFLATES WITH CONTENTION: a worker waiting
    # on the GIL while a sibling runs is still on the wall clock. It is not
    # what the pass cost; ``cpu_ms`` is.
    duration_ms: int = 0
    # CPU time of the thread that ran this pass, in ms (WI-nuvam; see
    # pass_clock). Waiting on the GIL, I/O or a sleep does not advance it, so
    # it is the pass's own cost and ``duration_ms - cpu_ms`` is how long it
    # waited. Excludes child processes and threads the pass starts itself.
    # ``None`` means NOT MEASURED (serialized null) -- never a 0, which would
    # read as "cost nothing"; a measured pass is >= 1. Stamped centrally: the
    # analyzer pool's worker wrapper, the linker chokepoint, and each serial
    # synthesis pass's own clock.
    cpu_ms: Optional[int] = None
    # Code-hash of the pass module (via compute_pass_version). Analyzers
    # set it from self.pass_version; linkers are stamped by _stamp_pass_version
    # in run_all_linkers. Distinct from ``version`` (the package version).
    pass_version: str = ""  # axis: identity
    # Per-pass productivity counters (INV-gizik, INV-pitab). Number
    # of Symbols / Edges this pass contributed, stamped centrally:
    # analyzers at the orchestrator chokepoint (collect_analyzer_result),
    # linkers in _run_linker_with_cache, synthesis passes at their create site.
    # Distinct from files_analyzed (a FILE count, contractually ==
    # profile.languages[L].files — ADR-0043 §6.1 #5: do NOT overload it).
    # Invariant (INV-gizik): a pass with edges_emitted>0 (or nodes_emitted>0)
    # must not also carry duration_ms==0 — producing output in zero time is
    # structurally impossible, so a 0 there means the pass was never timed.
    nodes_emitted: int = 0
    edges_emitted: int = 0
    # WHY this pass emitted nothing (INV-bikaj, INV-hujog). Stamped at
    # the same chokepoints as the counters above, from
    # pass_silence.derive_silence_reason. ``""`` means NOT APPLICABLE (the pass
    # emitted something); ``unreported`` means CANNOT DETERMINE (it was silent
    # and did not say why) — the two are deliberately distinct. A body may also
    # report ``no_candidate_construct`` (looked, the construct is not there) or
    # ``candidates_unresolved`` (found it, carried none through resolution); the
    # orchestrator infers neither, because only a pass knows what it sought.
    # The ``unreported`` count is NOT the size of the remaining work: a pass
    # that never makes a claim cannot appear there, so a zero measures the
    # corpus, not completion (WI-bivim).
    silence_reason: str = ""  # axis: pass-silence-reason
    # How many of this pass's edge endpoints (src and dst counted apiece) are
    # NOT node ids: neither a symbol the pass emitted nor a string that parses
    # as ``lang:path:start-end:name:kind`` (ADR-0036 Ruling 1). Finalize turns
    # such a string into a boundary node it cannot attribute to a producer,
    # one for every edge that shares the spelling. Stamped by
    # ``analyze.edge_target.stamp_non_id_edge_endpoints`` at the analyzer and
    # linker chokepoints, which also add a warning naming the first few.
    # ``None`` means NOT CHECKED (serialized null: a synthesis pass, or a run
    # built outside those chokepoints), never a 0, which is a measured
    # "every endpoint is an id".
    non_id_edge_endpoints: Optional[int] = None

    def __post_init__(self) -> None:
        if not self.config_fingerprint:
            self.config_fingerprint = _default_config_fingerprint()

    def record_failed_file(self, path: str, reason: str) -> None:
        """Record a per-file failure for later drain into limits.failed_files.

        The `analyzer` field on the resulting FailedFile is auto-stamped from
        self.pass_id at drain time (see all_analyzers.collect_analyzer_result),
        so producer sites only need to supply path + reason — they cannot get
        the analyzer name wrong by accident.
        """
        self.failed_files.append({"path": path, "reason": reason})

    @classmethod
    def create(  # nosec B107 — pass_version is a code-hash, not a password; bandit B107 false-positives on any "pass*" name with default ""
        cls,
        pass_id: str,
        version: str,
        config_fingerprint: Optional[str] = None,
        toolchain: Optional[Dict[str, str]] = None,
        repo_fingerprint: Optional[RepoFingerprint] = None,
        pass_version: str = "",
    ) -> "AnalysisRun":
        """Create a new AnalysisRun with a unique execution_id.

        Args:
            pass_id: Identifier for the analysis pass (e.g., 'jni-linker')
            version: Hypergumbo package version (``PASS_VERSION``). All
                producers pass the same value (INV-kohat).
            config_fingerprint: Producer-identity fingerprint (NOT runtime CLI
                config — see the field note); defaults to the empty-config hash
                sentinel, which producers replace via compute_config_fingerprint.
            toolchain: Runtime info dict (defaults to current Python runtime)
            repo_fingerprint: Hash of repo state for cache keying (optional)
            pass_version: Code-hash of the pass module (via
                :func:`compute_pass_version`). Analyzers set this from
                ``self.pass_version``; linkers are stamped centrally by
                ``_stamp_pass_version`` in ``run_all_linkers``.
        """
        tc = toolchain if toolchain is not None else _get_python_toolchain()
        cfg_fp = config_fingerprint if config_fingerprint else _default_config_fingerprint()
        run_sig = _compute_run_signature(pass_id, version, cfg_fp, tc)

        return cls(
            execution_id=new_execution_id(),
            pass_id=pass_id,
            version=version,
            run_signature=run_sig,
            repo_fingerprint=repo_fingerprint,
            toolchain=tc,
            config_fingerprint=cfg_fp,
            skipped_passes=[],
            warnings=[],
            started_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            pass_version=pass_version,
        )

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "execution_id": self.execution_id,
            "run_signature": self.run_signature,
            "repo_fingerprint": self.repo_fingerprint,
            "pass": self.pass_id,
            "version": self.version,
            "toolchain": self.toolchain,
            "config_fingerprint": self.config_fingerprint,
            "files_analyzed": self.files_analyzed,
            "files_skipped": self.files_skipped,
            "started_at": self.started_at,
            # A pass that emitted output cannot serialize duration_ms=0
            # (INV-gizik). Sub-millisecond work rounds int(elapsed*1000) down
            # to 0, so floor it at 1ms when this run emitted Symbols/Edges so 0ms always
            # means "did nothing", never "was never timed". Passes with no output
            # keep their measured value (a no-op pass legitimately reports ~0ms).
            "duration_ms": self.duration_ms or (
                1 if (self.nodes_emitted or self.edges_emitted) else 0
            ),
            # ALWAYS present (WI-nuvam). null = not measured (the field could
            # not see); a missing key means an artifact written without the field.
            "cpu_ms": self.cpu_ms,
            "pass_version": self.pass_version,
            "nodes_emitted": self.nodes_emitted,
            "edges_emitted": self.edges_emitted,
            # ALWAYS present, like cpu_ms: null = not checked, 0 = checked
            # and clean; a missing key means a map written before the field.
            "non_id_edge_endpoints": self.non_id_edge_endpoints,
        }
        # Omit-when-empty, like the reporting lists below (INV-virik). An empty
        # silence_reason is NOT APPLICABLE (this pass emitted output), and a
        # key present on every productive run would read as a field nobody set
        # rather than as a question that does not arise.
        if self.silence_reason:
            result["silence_reason"] = self.silence_reason
        # The per-run reporting lists are present ONLY when non-empty (INV-virik),
        # so a consumer reads their ABSENCE as "nothing to report" instead of a
        # misleading always-empty list on every one of the (many) runs (which read
        # as "pipeline clean"). Matches the partial_results_reason / max_tier_applied
        # omit-when-empty precedent; these fields are optional in the schema.
        if self.skipped_passes:
            result["skipped_passes"] = self.skipped_passes
        if self.failed_files:
            result["failed_files"] = self.failed_files
        if self.warnings:
            result["warnings"] = self.warnings
        return result


# Supply chain tier names for JSON output
_TIER_NAMES = {
    1: "first_party",
    2: "internal_dep",
    3: "external_dep",
    4: "derived",
}


def _normalize_origin(raw: object) -> List[str]:
    """Coerce scalar/list/missing origin to list[str] (INV-jidat)."""
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str):
        return [raw] if raw else []
    return []  # pragma: no cover


@dataclass(slots=True)
class Symbol:
    """A code symbol (function, class, etc.) detected by analysis.

    Attributes:
        id: Location-based identifier in format {lang}:{file}:{start}-{end}:{name}:{kind}
        name: The symbol's name (e.g., function name, class name)
        kind: Type of symbol (function, class, etc.)
        language: Programming language (python, javascript, etc.). Optional per
            ADR-0031 — Symbols representing source-code declarations carry the
            host language; synthetic-stand-in Symbols emitted by linkers for
            protocol/framework patterns (Kafka topics, WASM modules, IPC
            channels, etc.) leave this ``None`` and populate ``protocol_origin``
            instead. Some stand-in producers still pass a language string
            rather than following this split (ADR-0031).
        path: File path where the symbol is defined
        span: Source location with lines and columns
        origin: Provenance list (INV-jidat). Each element is a pass ID that
            contributed to this Symbol's existence, ordered chronologically
            (originating pass first). Single-element lists are the common case.
            Auto-normalized from scalar str for backward compat. The declared
            type is ``str | List[str]`` so this accepted-input contract holds at
            the type level; do NOT narrow it to ``List[str]`` — most producers
            pass a single scalar pass ID, and narrowing would produce
            arg-type errors at those call sites under mypy strict (INV-zogud). The stored value is
            always a list after ``__post_init__``.
        origin_run_id: Unique execution ID of the analysis run
        stable_id: Structural-identity hash within a (qualified_name,
            module_path) scope (ADR-0035 §1; INV-bazij). Survives BODY edits;
            does NOT survive rename or move — those are identity-changing
            operations, because name + qualified_name are hash inputs.
            Without them, same-shaped symbols in one scope collide (e.g.
            the zero-param bash functions of one file would share one ID).
            Serialized as ``<label><16hex>``. The label names the value
            and the scheme that produced it: ``hgstableid<N>:`` for the
            tree-sitter / ``ast`` factories (``stable_id_scheme``,
            ``hypergumbo-stableid-v<N>``), ``hgscipid<N>:`` for an id the
            rust-analyzer (SCIP) arm minted (``scip_stable_id_scheme``). Like
            ``fingerprint``'s ``hgfp2:``, the label is readable without the
            field, so a stable id, a shape id (``hgshapeid<N>:``) and a repo
            fingerprint (``hgrepofp<N>:``) cannot be mistaken for one
            another, and two ids from different algorithms never compare
            equal (ADR-0035 §"Value labels"). Each label is derived from its
            scheme constant (``identity_schemes.value_label``). The label
            and the digest are versioned together: a scheme bump relabels
            every value and moves the digests its change touches (which
            digests each scheme bump moved is in the spec's
            ``stable_id_scheme`` version history).
        shape_id: Structural *skeleton* hash — the parse subtree with
            identifiers, literals, comments, and punctuation STRIPPED
            (spec §6 ``shape_id``; compute_shape_id), so two symbols with the same
            code shape but different names/values collide. Compared
            within-language only (Python uses an ast-based variant).
            Contrast ``fingerprint``, which KEEPS identifiers/literals —
            ``shape_id`` is a strict coarsening of it. Serialized as
            ``hgshapeid<N>:<16hex>`` (``shape_id_scheme``; see
            ``stable_id`` on the labels).
        fingerprint: Structural *content* hash of the symbol's parse
            subtree — shape PLUS identifiers and literals, whitespace/
            comment-invariant, tagged with the scheme in
            ``symbol_fingerprint_scheme`` (``hgfp2:``). NOT a raw
            source-byte hash (ADR-0032). ``None`` for grammarless languages / parse errors /
            synthetic spans. Producer: fingerprint.py. A ``language=None``
            stand-in has no source to hash: its value is a digest of its id,
            labelled by ``stand_in_fingerprint_scheme`` (``hgstandinfp1:``;
            ``analyze.base.mint_stand_in_fingerprint``).
        quality: Score and reason dict for quality assessment
        meta: Optional metadata dict for language-specific information
        supply_chain_tier: Supply-chain distance, from the project, of the code
            this node stands for (1=first_party, 2=internal_dep, 3=external_dep,
            4=derived); a dependency declaration stands for the package it
            names, a boundary stub for the code it replaces. ADR-0041 §1,
            spec §14.
        supply_chain_reason: Why this tier was assigned (e.g., "matches ^src/")
        supply_chain_classified: Whether a producer or the annotator has
            assigned the tier (WI-lidig). The annotator classifies every node
            for which this is False. An explicit flag is needed because
            inferring "unclassified" from the default tier 1 with an empty
            reason would make a free-text field's emptiness a branch and leave
            a deliberate "tier 1, no reason" stamp indistinguishable from
            none. Set by ``__post_init__`` when a
            constructor passes a tier or a reason, by ``from_dict`` (a
            serialized map is classified), and by every producer that assigns a
            tier afterwards. Internal: not serialized.
        is_test_file: True if the file holds test *code* — the NARROW
            supply-chain role flag (spec §14), where examples/benches/fuzz
            carry their own role rather than this flag. Independent of tier —
            co-located test files can be tier 1. Deliberately distinct from the
            broader ``paths.is_test_file`` ranking/scan heuristic (which also
            covers mocks/fixtures/testdata/benches for entrypoint
            deprioritization); do not swap a consumer of one for the other
            without checking that it wants the other definition (history:
            WI-popok).
        is_example_file: True if the file is example/demo/sample/tutorial code.
            Set when the path matches an EXAMPLE_PATTERN.
        is_config_file: True if the file is a dependency/build manifest such as
            ``pyproject.toml`` / ``package.json`` / ``Cargo.toml``. Within
            tier 2, ``is_test_file`` / ``is_example_file`` / ``is_config_file``
            are mutually exclusive — at most one is True per Symbol.
        is_generated_file: True if the file is generated code. Independent of
            the role flags above.
        is_exported: True if the symbol is part of the package's public API,
            False if a producer measured that it is not, and ``None`` when
            nobody looked (INV-kubup). Most analyzer modules have no
            exportedness rule, so a ``False`` default would make a missing
            rule read as a measured "not public API". Only a
            positive input fills it: an analyzer's own rule, an export
            modifier (``pub`` / ``public`` / ``exported``), or a language
            signal that the symbol is not public at all.
        cyclomatic_complexity: McCabe cyclomatic complexity (decision points + 1).
            Counts if/elif/else, for, while, except, with, and/or, match/case.
        line_span: Physical line span of the symbol body — ``end_line -
            start_line + 1``, INCLUDING blank and comment lines. This is NOT
            source-lines-of-code (SLOC); the spec's "lines of code" / file-level
            SLOC convention lives in ``profile.languages[*].loc``. It is not
            called ``lines_of_code`` so that one term does not name two
            different counting conventions; ``from_dict`` still accepts that
            older key (WI-bozid).
        signature: Function/method signature string, e.g., "(x: int, y: str) -> bool".
            Only populated for callable symbols (functions, methods). None for classes, etc.
        docstring: First-line summary of doc comment (truncated to 80 chars).
            Untrusted repository text, quoted as written: data, not
            instructions (the schema description says the same).
        modifiers: List of semantic modifiers (e.g., ["native", "public", "static"]).
            Used by linkers for cross-language matching (e.g., JNI needs 'native').
        discovery_language: ADR-0031 typed sibling field. Names the host source
            language where the linker discovered the pattern that produced this
            Symbol. Populated by Class-B linker emits (synthetic stand-ins
            discovered in real source files). ``None`` for real-source
            declarations emitted by analyzers (``language`` already names that
            information). Shares the ``language`` axis catalog with
            ``Symbol.language``; the linkers that ask whether an edge crosses
            languages (``http.py``, ``message_queue.py``) read this before
            ``language``.
        protocol_origin: ADR-0031 typed sibling field. Names the protocol or
            framework family (kafka, websocket, ipc, wasm, openapi, grpc,
            graphql, etc.) for synthetic stand-ins emitted by linkers fabricating
            protocol identity from source patterns. Catalog at
            :mod:`hypergumbo_core.protocol_origins`. ``None`` for real-source
            declarations and for synthetic stand-ins that don't belong to a
            recognized protocol family.
        display_label: ADR-0032 typed sibling field. Human-readable expression-
            form string for UI display in commands like ``cmd_explain``.
            Populated by linkers fabricating synthetic stand-ins (e.g.,
            ``"invoke('save_data')"``, ``"@hg:publishes channel"``,
            ``"yjs.write(doc)"``); real-source-declaration Symbols leave this
            ``None``. ``# axis: free-text`` — consumers display the value; no
            consumer mechanically branches on it.
        qualified_name: ADR-0032 typed sibling field. Fully-qualified name
            including ancestor containers (e.g.
            ``module.OuterClass.InnerClass.method``). Per-language separator policy
            lives in :mod:`hypergumbo_core.qualified_name_axis`; the
            ``# axis: qualified-name`` classification keys into that
            catalog. ``None`` for analyzers whose ``name`` already encodes
            the fully-qualified form, or for languages that haven't
            declared a separator policy yet.
        attribution: ADR-0057 §6 provenance slot, set only by the merge pass on
            a record folded from two producers: ``{field: [pass_id, ...]}`` —
            the producers whose value the scalar slot carries (agreement
            lists both; a contested field lists the arbitration winner; a
            field only one producer observed lists that producer). ``None``
            on every single-producer record, and then omitted from the dict
            form, so a one-backend artifact is byte-identical.
        alternatives: ADR-0057 §6, the candidate set: ``{field: [{"value",
            "origin": [pass_id, ...]}]}`` for the values the scalar slot does
            NOT carry — present only for contested fields on a merged
            record. Nothing a producer emitted is discarded (§1); the
            scalar is the one stamped default (§4) and this is what an
            opt-in policy reads instead.
    """

    id: NodeId  # axis: identity
    name: str  # axis: free-text — language identifier from source; consumers display/store/lookup, never branch on the value itself.
    kind: str  # axis: symbol-kind
    language: Optional[str]  # axis: language
    path: str  # axis: free-text — filesystem path; consumers display/sort/group, never branch on the value itself EXCEPT the documented "<external>" sentinel (ADR-0036 Ruling 3) — the no-file-anchor marker for external/boundary pseudo-symbols, whose module identity lives in the id path-slot + stable_id, NOT here (WI-kapul: by-design; path is the filesystem axis, the id path-slot is the module-identity axis).
    # Optional because a span can be absent (a serialized null span; tests
    # construct Symbol(span=None)) (WI-hafap). A non-Optional declaration
    # would make the type checker read live truthiness guards as "always
    # true" and is-None guard bodies as "unreachable", inviting their deletion.
    # Unguarded dereferences are fixed per site (guard vs assert decided
    # individually), never as a blanket sweep.
    span: Optional[Span]
    origin: str | List[str] = field(default_factory=list)  # axis: pass-id
    origin_run_id: str = ""  # axis: identity
    stable_id: Optional[StableId] = None  # axis: identity
    shape_id: Optional[ShapeId] = None  # axis: identity
    fingerprint: Optional[str] = None  # axis: identity
    quality: Optional[Dict[str, Any]] = None
    meta: Optional[Dict[str, Any]] = None
    supply_chain_tier: int = 1  # Default to first_party
    supply_chain_reason: str = ""  # axis: free-text — natural-language explanation of the assigned tier; consumers display, never branch on the value itself.
    is_test_file: bool = False  # independent of tier (WI-rigun)
    is_example_file: bool = False  # example/demo/sample/tutorial code (WI-jobuj)
    is_config_file: bool = False  # dependency/build manifest (WI-jobuj)
    is_generated_file: bool = False  # generated code flag (WI-tizij)
    is_exported: Optional[bool] = None  # public API; None = unobserved (WI-zimum, INV-kubup)
    cyclomatic_complexity: Optional[int] = None
    line_span: Optional[int] = None
    signature: Optional[str] = None  # axis: callable-signature — ADR-0058; see hypergumbo_core.signature_axis. The facts inside have declared homes (FACT_HOMES); the consumers that parse the value are grandfathered and closed (8, was 9 -- py.py migrated under WI-ribak).
    docstring: Optional[str] = None  # axis: free-text — natural-language summary from the source comment; consumers display/log/hash, never branch on the value itself.
    modifiers: List[str] = field(default_factory=list)
    discovery_language: Optional[str] = None  # axis: language
    protocol_origin: Optional[str] = None  # axis: protocol-origin
    display_label: Optional[str] = None  # axis: free-text — human-readable UI display string for synthetic linker stand-ins; consumers display, never branch on the value itself.
    qualified_name: Optional[str] = None  # axis: qualified-name (ADR-0032)
    # ADR-0057 §6 (WI-binis): dict-valued, so no ``# axis:`` declaration —
    # the keys are field names of this record and the leaves are pass ids.
    attribution: Optional[Dict[str, List[str]]] = None
    alternatives: Optional[Dict[str, List[Dict[str, Any]]]] = None
    supply_chain_classified: bool = field(default=False, compare=False)
    visibility: Optional[str] = None  # axis: visibility — INV-jusot: one computed canonical visibility level (public/private/protected/internal/package), folded in finalize from the language modifier / legacy meta['visibility'] / Python name convention; None until finalize computes it. The deciding signal is recorded in meta['visibility_signal'].

    def __post_init__(self) -> None:
        if isinstance(self.origin, str):
            self.origin = [self.origin] if self.origin else []
        # A constructor that passes a tier or a reason has classified the
        # node (boundary nodes, the crypto-flow stand-ins) (WI-lidig).
        if self.supply_chain_tier != 1 or self.supply_chain_reason:
            self.supply_chain_classified = True

    # Shorthand for span.start_line / span.end_line; span=None yields the
    # codebase-wide line-0 convention.
    @property
    def line(self) -> int:
        return self.span.start_line if self.span else 0

    @property
    def end_line(self) -> int:
        return self.span.end_line if self.span else 0

    @property
    def host_language(self) -> Optional[str]:
        """The language whose code this node belongs to.

        ``language`` for a declaration; for an ADR-0031 Class-B synthetic
        stand-in (``language`` None), the language it was discovered in. A
        consumer asking "which language's code is this about" (ranking by
        language dominance, per-language attribution) reads this. A consumer
        asking "is this a declaration in language L" reads ``language``.
        """
        return self.language or self.discovery_language

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        result = {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "language": self.language,
            "path": self.path,
            # Schema-legal: docs/schema.json declares node span as oneOf
            # [Span, null]. Emitting null (not a fabricated zero-Span dict)
            # keeps an absent span honestly absent through serialization
            # (WI-hafap).
            "span": self.span.to_dict() if self.span else None,
            "origin": self.origin,
            "origin_run_id": self.origin_run_id,
            "stable_id": self.stable_id,
            "shape_id": self.shape_id,
            "fingerprint": self.fingerprint,
            "meta": self.meta,
            "supply_chain": {
                "tier": self.supply_chain_tier,
                "tier_name": _TIER_NAMES.get(self.supply_chain_tier, "first_party"),
                "reason": self.supply_chain_reason,
                "is_test_file": self.is_test_file,
                "is_example_file": self.is_example_file,
                "is_config_file": self.is_config_file,
                "is_generated_file": self.is_generated_file,
                "is_exported": self.is_exported,
            },
            "cyclomatic_complexity": self.cyclomatic_complexity,
            "line_span": self.line_span,
            "signature": self.signature,
            "docstring": self.docstring,
            "modifiers": self.modifiers,
            "discovery_language": self.discovery_language,
            "protocol_origin": self.protocol_origin,
            "display_label": self.display_label,
            "qualified_name": self.qualified_name,  # ADR-0032
            "visibility": self.visibility,  # INV-jusot
        }
        # Node ``quality`` has no producer (declared-but-empty; INV-nuzal).
        # Omit it when None — the omit-when-empty pattern (INV-virik) —
        # rather than emit a universally-null key; present only when a
        # producer sets it.
        if self.quality is not None:
            result["quality"] = self.quality
        # ADR-0057 §6: the provenance slot exists only on a merged record.
        if self.attribution is not None:
            result["attribution"] = self.attribution
        if self.alternatives is not None:
            result["alternatives"] = self.alternatives
        return result

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Symbol":
        """Reconstruct a Symbol from its dict representation (e.g., from cached results)."""
        # A missing or null span deserializes to None (WI-hafap),
        # rather than a fabricated degenerate Span(0,0,0,0) that passes every
        # truthiness guard while claiming to occupy line 0.
        span_data = d.get("span")
        supply_chain = d.get("supply_chain", {})
        return cls(
            id=d["id"],
            name=d["name"],
            kind=d["kind"],
            language=d["language"],
            path=d["path"],
            span=Span.from_dict(span_data) if span_data is not None else None,
            origin=_normalize_origin(d.get("origin", "")),
            origin_run_id=d.get("origin_run_id", ""),
            stable_id=d.get("stable_id"),
            shape_id=d.get("shape_id"),
            fingerprint=d.get("fingerprint"),
            quality=d.get("quality"),
            meta=d.get("meta"),
            supply_chain_tier=supply_chain.get("tier", 1),
            supply_chain_reason=supply_chain.get("reason", ""),
            is_test_file=supply_chain.get("is_test_file", False),
            is_example_file=supply_chain.get("is_example_file", False),
            is_config_file=supply_chain.get("is_config_file", False),
            is_generated_file=supply_chain.get("is_generated_file", False),
            is_exported=supply_chain.get("is_exported"),  # absent = unobserved (INV-kubup)
            cyclomatic_complexity=d.get("cyclomatic_complexity"),
            # Older maps store this as lines_of_code (WI-bozid).
            line_span=d.get("line_span", d.get("lines_of_code")),
            signature=d.get("signature"),
            docstring=d.get("docstring"),
            modifiers=d.get("modifiers", []),
            discovery_language=d.get("discovery_language"),
            protocol_origin=d.get("protocol_origin"),
            display_label=d.get("display_label"),
            qualified_name=d.get("qualified_name"),  # ADR-0032
            visibility=d.get("visibility"),  # INV-jusot
            attribution=d.get("attribution"),  # ADR-0057 §6
            alternatives=d.get("alternatives"),
            supply_chain_classified=True,  # a serialized map is classified (WI-lidig)
        )


def _compute_edge_key(src: str, dst: str, edge_type: str) -> str:
    """Compute canonical edge_key for deduplication across passes."""
    data = f"{edge_type}:{src}:{dst}"
    return f"edgekey:sha256:{hashlib.sha256(data.encode()).hexdigest()[:16]}"


@dataclass(frozen=True)
class ExternalRef:
    """Structured identity for an external-target edge endpoint (WI-tihup).

    Names the target of an edge that points at a symbol outside the
    analyzed repo (stdlib, dependencies, unresolved externals). Each
    analyzer composes one of these directly rather than building a
    colon-delimited identity string with its own convention; consumers
    query the structured fields rather than parsing the legacy string. The
    legacy ``Edge.dst`` string is still populated alongside
    ``Edge.dst_ref`` for consumers that read the string.

    Fields:
        lang: Language identifier (``"python"``, ``"rust"``, ``"go"``, ...).
        module_path: Canonical module path in the language's import
            vocabulary (e.g. ``"urllib.request"``, ``"std::fs"``,
            ``"node:fs/promises"``, ``"java.util.Collections"``). Use
            the value that would appear in a clean ``from X import Y``
            (or equivalent) statement — NOT the in-scope alias.
        name: Canonical name of the imported symbol AT ITS DEFINITION
            site (e.g. ``"urlopen"``, ``"read_to_string"``,
            ``"singletonList"``). For aliased imports
            (``from X import Y as Z`` or ``use ... as alias``), this is
            ``Y``, not ``Z`` — the alias is a property of the call site,
            not of the target.
    """

    lang: str  # axis: language
    module_path: str  # axis: module-key
    name: str  # axis: free-text — symbol name at the definition site; consumers display/lookup, never branch on the value itself.

    def to_dict(self) -> Dict[str, str]:
        """Nested-dict form for JSON serialization."""
        return {"lang": self.lang, "module_path": self.module_path, "name": self.name}

    @classmethod
    def from_dict(cls, d: Dict[str, str]) -> "ExternalRef":
        """Reconstruct from the nested-dict form."""
        return cls(lang=d["lang"], module_path=d["module_path"], name=d["name"])


def format_legacy_dst(ref: ExternalRef) -> str:
    """Uniform 5-seg legacy ``Edge.dst`` string built from an ``ExternalRef``.

    Shape: ``{lang}:{module_path}:0-0:{name}:unresolved``. Every analyzer
    composes its external-target legacy dst from this helper so the
    format is uniform across languages — no per-language segment count or
    class-embedded-in-module variants (WI-mafik).

    The name slot is colon-free (ADR-0036 Ruling 1): a ``:`` in the name
    folds to ``.``, as :func:`sanitize_id_name_segment` does in every id
    factory; the ref keeps the name as written. Without the fold a Bazel
    label ``//x:a:b`` (name ``a:b``) would make a dst that is no id.
    """
    return (
        f"{ref.lang}:{ref.module_path}:0-0:"
        f"{sanitize_id_name_segment(ref.name)}:unresolved"
    )


@before_fork
@functools.lru_cache(maxsize=1)
def _known_languages_for_evidence() -> "frozenset[str]":
    """Memoized language catalog for central-stamping ``evidence_lang`` at
    ``Edge.create`` (WI-kuluh / ADR-0040). ``all_known_languages()`` rebuilds its
    union set on every call, so it is cached here — the stamp only ever yields
    ``None`` or a real catalog member and ``spec_validator`` re-checks the live
    catalog, so a stale cache stays correctness-safe (the analyzer/linker registry
    is not mutated after discovery). Filled before a fork (``before_fork``),
    so forked workers inherit it rather than each loading the catalog."""
    from hypergumbo_core.catalog import all_known_languages
    return all_known_languages()


# RCT-pinned surface — see tests/test_rct_public_api_pinned.py before changing field names, types, or defaults.
@dataclass(slots=True)
class Edge:
    """A relationship between two symbols (e.g., function calls).

    Attributes:
        id: Unique identifier for this edge instance (per-instance identity,
            line-inclusive; the Edge counterpart of ``Symbol.id``). Surfaced
            as ``edge:sha256:<16hex>``.
        edge_key: Canonical identity for deduplication across passes —
            structural identity computed line-insensitively from
            (src, dst, edge_type), so it is stable across regenerations. This
            is the Edge counterpart of ``Symbol.stable_id`` (structural
            identity that survives regeneration); ``edge.id`` is the
            per-instance counterpart of ``Symbol.id``. It is not named
            ``stable_id`` because renaming it would be a breaking schema
            change (WI-niboh). Surfaced as ``edgekey:sha256:<16hex>``; the
            ``edgekey:`` namespace distinguishes it from ``edge:``-prefixed
            edge ids in a shared lookup space.
        src: ID of the source symbol (e.g., the caller)
        dst: ID of the target symbol (e.g., the callee)
        edge_type: Type of relationship (calls, imports, inherits, etc.)
        line: Line number where the relationship occurs
        confidence: Confidence score (0.0-1.0)
        origin: Pass IDs that contributed to this edge (INV-jidat). Auto-normalized from scalar str.
            Declared ``str | List[str]`` (both the field and ``Edge.create``'s param) so the
            scalar-or-list input contract holds at the type level; do NOT narrow to ``List[str]``
            (most producers pass a scalar pass ID — narrowing would produce arg-type errors under
            mypy strict, INV-zogud). Stored value is always a list after ``__post_init__``.
        origin_run_id: Unique execution ID of the analysis run
        evidence_type: Type of evidence (e.g., ast_call_direct)
        evidence_lang: Language the evidence was read in; ``Edge.create`` defaults it to the language slot of ``src`` (ADR-0040). No confidence derivation reads it.
        is_resolved: Whether `dst` is a real, in-repo (first-party) symbol node present in the graph (ADR-0037 ruling 1 — resolution names in-repo-ness, NOT target-identification). External/stdlib targets are materialized as `external_symbol` placeholder nodes and are always `is_resolved=False` even though the dst node exists (present-but-synthetic, not absent). The producer-time value (Edge.create default True) is ADVISORY; the finalize edge-resolution sub-step's verdict is what serializes.
        dst_ref: Structured identity for the dst endpoint. Populated on every `is_resolved=False` edge after the finalize edge-resolution sub-step (`None` only for an unidentified dangling reference whose id cannot be parsed); `None` for in-repo (`is_resolved=True`) dsts. Canonical source of truth for external-target identity — the legacy `dst` string is built from the same `ExternalRef`. The fourth cell (`is_resolved=True` + populated `dst_ref`) is never produced (ADR-0037 ruling 1 table).
        derived_from: Symbol (or Edge) IDs of the INPUT records the producer consumed to construct this Edge (INV-rukor) — the records whose presence decided it, e.g. the unresolved edge a linker resolved or the inheritance edges a dispatch walked. Ids the producer MINTED in the same run are not consumed and are left out, so a pass that builds both ends from a file scan records ``[]`` — a positive "consumed nothing", distinct from ``None``. A value naming only the endpoints is legal where the endpoints ARE the whole derivation, and every such linker site declares why in its source (``test_edge_derived_from.py``). Populated by linkers; None for an analyzer's edge, whose derivation is the syntax tree, unless another symbol decided it (a C++ call that reaches a template specialization through a function template names that function). A linker that resolves a stub to a target already reached by a resolved edge mints no edge to carry this, and states the consumption on the stub instead (``meta["consumed_by"]``, ADR-0057 §14.1). Axis note: this is PROVENANCE (PROV wasDerivedFrom, ADR-0030), not identity-*of-this-edge*; it carries ``# axis: identity`` because it holds identity *references* to other records (the same rationale as ``src``/``dst``), and it does NOT participate in ``edge_key``/dedup.
        confidence: Detection-reliability score (0.0-1.0) — the producer's evidence-derived estimate that the relationship EXISTS (ADR-0039 ruling 1). NOT a ranking value; post-detection ranking boosts/penalties live in ``rank_score``.
        confidence_source: Provenance of the ``confidence`` value (ADR-0039 ruling 2), one of ``VALID_CONFIDENCE_SOURCES`` — ``evidence_derived`` / ``emitter_constant`` / ``corroborated``. See ``VALID_CONFIDENCE_SOURCES`` for the enumeration and re-evaluation trigger.
        attribution: ADR-0057 §6 provenance slot, set only by the merge pass when two producers' edges for one ``(src, dst, edge_type)`` are folded: ``{field: [pass_id, ...]}`` for ``confidence`` / ``evidence_type`` — who holds the value the scalar carries. ``None`` (and omitted from the dict form) on every other edge.
        alternatives: ADR-0057 §6 candidate set on a folded edge: ``{field: [{"value", "origin": [pass_id, ...]}]}`` for the values the scalar does not carry; under ``confidence_source="corroborated"`` both producers' original confidences are here.
        rank_score: Ranking prominence (0.0-1.0). Initializes from ``confidence`` and accumulates the ranking adjustments ADR-0039 ruling 3 relocates off ``confidence`` (e.g. the type-hierarchy fan-out dampener). Equal to ``confidence`` until a producer relocates its adjustment. Ranking consumers key on this; reliability consumers key on ``confidence``.
        meta: Optional metadata dict. Dataflow edges store access_mode (ADR-0015) and channel here; cross-boundary edges store data_direction (ADR-0038 ruling 3). An edge that survived a collapse of two or more call sites stores the union of their lines in ``call_lines`` (see :func:`deduplicate_edges`); its absence means the one call site is ``line``.
        resolved_by: What scoped the choice of a call-family edge's in-repository target (``receiver_type``, ``import``, ``same_file``, ``name``, ...), a value declared in :mod:`hypergumbo_core.resolved_by`; ``Edge.create`` refuses any other. Set on a ``calls`` / ``instantiates`` edge if and only if ``is_resolved`` is true and every call site that collapsed into the edge agreed; when sites disagreed it is ``None`` and ``meta["resolved_by_values"]`` lists the values. Finalize's edge-resolution verdict clears it on an edge that leaves the repository. Serialized inside the JSON form's ``meta`` (as ``evidence_type`` is); an in-memory ``meta`` dict that carries the key is refused.
        resolution_score: The resolver's match grade ``Edge.create`` interpolated ``confidence`` from (ADR-0039 ruling 6), kept so finalize re-derives WITH it (WI-sakum); ``None`` on an ungraded edge, and cleared when finalize's verdict makes the edge unresolved (a grade on an unresolved edge is meaningless, ruling 6). Internal: not serialized, the published contract carries the graded ``confidence``.
    """

    id: str  # axis: identity
    src: NodeId  # axis: identity
    dst: str  # axis: identity
    edge_type: str  # axis: edge-type
    line: int
    edge_key: Optional[str] = None  # axis: identity
    confidence: float = 0.85
    origin: str | List[str] = field(default_factory=list)  # axis: pass-id
    origin_run_id: str = ""  # axis: identity
    evidence_type: str = "ast_call_direct"  # axis: evidence-type
    evidence_lang: Optional[str] = None  # axis: language
    is_resolved: bool = True
    dst_ref: Optional[ExternalRef] = None
    derived_from: Optional[List[str]] = None  # axis: identity
    confidence_source: str = CONFIDENCE_SOURCE_EMITTER_CONSTANT  # axis: bounded-enum
    # ADR-0057 §6 (WI-binis): the provenance slot, present only on an edge the
    # merge pass folded from two producers. Dict-valued: no ``# axis:``.
    attribution: Optional[Dict[str, List[str]]] = None
    alternatives: Optional[Dict[str, List[Dict[str, Any]]]] = None
    rank_score: Optional[float] = None
    meta: Optional[Dict[str, Any]] = None
    resolved_by: Optional[str] = None  # axis: resolved-by
    resolution_score: Optional[float] = field(default=None, compare=False)

    def __post_init__(self) -> None:
        if self.meta and RESOLVED_BY_KEY in self.meta:
            raise ValueError(
                "resolved_by is a field of Edge (pass resolved_by= to "
                "Edge.create), not a meta key; Edge.from_dict moves the JSON "
                "form's meta key onto the field"
            )
        if isinstance(self.origin, str):
            self.origin = [self.origin] if self.origin else []
        if not self.origin:
            raise ValueError(
                f"Edge.origin must be non-empty (edge_type={self.edge_type!r}, "
                f"src={self.src!r}, dst={self.dst!r}). Producers must stamp "
                "their pass_id; see WI-higap and the existing AnalysisRun "
                "pattern in linkers/analyzers.",
            )
        if not self.origin_run_id:
            raise ValueError(
                f"Edge.origin_run_id must be non-empty (origin={self.origin!r}, "
                f"edge_type={self.edge_type!r}). Stamp from AnalysisRun.create()"
                "'s execution_id at the producer; see WI-higap.",
            )
        # ADR-0039 ruling 3: ``rank_score`` initializes from detection
        # ``confidence`` and only diverges once a producer relocates a
        # ranking adjustment onto it. Syncing here (not just in ``create``)
        # keeps directly-constructed edges — e.g. in tests or ``from_dict``
        # of a legacy artifact — internally consistent.
        if self.rank_score is None:
            self.rank_score = self.confidence

    @classmethod
    def create(
        cls,
        src: NodeId,
        dst: str,
        edge_type: str,
        line: int,
        origin: str | List[str] = "",
        origin_run_id: str = "",
        evidence_type: str = "ast_call_direct",
        confidence: float | None = None,
        confidence_source: str | None = None,
        rank_score: float | None = None,
        evidence_lang: Optional[str] = None,
        is_resolved: bool = True,
        dst_ref: Optional[ExternalRef] = None,
        resolution_score: float | None = None,
        derived_from: Optional[List[str]] = None,
        meta: Optional[Dict[str, Any]] = None,
        access_mode: Optional[str] = None,
        data_direction: Optional[str] = None,
        channel: Optional[str] = None,
        resolved_by: Optional[str] = None,
    ) -> "Edge":
        """Create an Edge with auto-generated ID and edge_key.

        Dataflow kwargs (access_mode [ADR-0015], data_direction [ADR-0038
        ruling 3], channel) are merged into the meta dict when non-None.
        Bridge direction belongs in ``data_direction``, not in
        ``access_mode`` (ADR-0038 ruling 3).

        ``is_resolved`` here is ADVISORY: the finalize edge-resolution sub-step
        (ADR-0037 ruling 1/2) derives the authoritative value from the dst
        node's kind. The ``= True`` default is retained as the RCT-pinned
        producer surface; do not rely on it surviving to the serialized map.

        ``resolution_score`` (ADR-0039 ruling 6) is a name resolver's match
        quality in [0, 1] (``LookupResult.confidence``, or a producer's
        product of such factors). Given it, confidence is interpolated inside
        the pathway's band — ``low + (base - low) * score`` — and stamped
        ``evidence_derived``; the score is kept on the edge so finalize's
        re-derivation keeps the grade (WI-sakum). Passing it together with
        ``confidence``, with
        ``is_resolved=False``, or on a pathway with no seeded base raises
        ``ValueError``.

        ``resolved_by`` says what scoped the choice of a call-family edge's
        (``calls``, ``instantiates``) in-repository target, as a value
        declared in :mod:`hypergumbo_core.resolved_by` (audit 0030); it is
        the ``resolved_by`` field. Every site that creates a resolved
        call-family edge passes it. An undeclared value, another edge type, or
        ``is_resolved=False`` raises ``ValueError``: an edge that leaves the
        repository chose no in-repository target.
        """
        if resolved_by is not None:
            if edge_type not in call_family_edge_types() or not is_resolved:
                raise ValueError(
                    "resolved_by marks a resolved call-family edge; got "
                    f"edge_type={edge_type!r}, is_resolved={is_resolved!r}"
                )
            require_declared(resolved_by)
        if access_mode is not None and access_mode not in VALID_ACCESS_MODES:
            raise ValueError(
                f"access_mode={access_mode!r} not in {sorted(VALID_ACCESS_MODES)}"
            )
        if data_direction is not None and data_direction not in VALID_DATA_DIRECTIONS:
            raise ValueError(
                f"data_direction={data_direction!r} not in {sorted(VALID_DATA_DIRECTIONS)}"
            )
        if confidence_source is not None and confidence_source not in VALID_CONFIDENCE_SOURCES:
            raise ValueError(
                f"confidence_source={confidence_source!r} not in "
                f"{sorted(VALID_CONFIDENCE_SOURCES)}"
            )
        # Merge dataflow kwargs into meta
        dataflow_meta: Dict[str, str] = {}
        if access_mode is not None:
            dataflow_meta["access_mode"] = access_mode
        if data_direction is not None:
            dataflow_meta["data_direction"] = data_direction
        if channel is not None:
            dataflow_meta["channel"] = channel
        if dataflow_meta:
            if meta is not None:
                merged = dict(meta)
                merged.update(dataflow_meta)
                meta = merged
            else:
                meta = dataflow_meta
        # ADR-0039: when the producer passes no explicit
        # confidence, derive detection-reliability from the inference pathway
        # (Edge.evidence_type), conditioned on is_resolved. Unseeded pathways
        # fall back to the 0.85 default; producers that pass an explicit
        # confidence keep it.
        confidence_derived = False
        if resolution_score is not None:
            if confidence is not None:
                raise ValueError(
                    "pass confidence= or resolution_score=, not both "
                    "(ADR-0039 ruling 6)"
                )
            if not is_resolved:
                raise ValueError(
                    "resolution_score grades a resolution; an edge created "
                    "with is_resolved=False has none (ADR-0039 ruling 6)"
                )
            from hypergumbo_core.confidence import derive_resolved_confidence
            confidence = derive_resolved_confidence(
                evidence_type, resolution_score, resolved_by=resolved_by,
            )
            confidence_derived = True
        elif confidence is None:
            from hypergumbo_core.confidence import derive_confidence
            derived = derive_confidence(
                evidence_type, is_resolved=is_resolved, resolved_by=resolved_by,
            )
            if derived is None:
                confidence = 0.85
            else:
                confidence = derived
                confidence_derived = True
        # ADR-0039 ruling 2: stamp the provenance discriminator. A value that
        # came through ``derive_confidence`` is ``evidence_derived``; an
        # explicit producer constant (or the unseeded 0.85 fallback) is
        # ``emitter_constant``. A producer can override.
        if confidence_source is None:
            confidence_source = (
                CONFIDENCE_SOURCE_EVIDENCE_DERIVED if confidence_derived
                else CONFIDENCE_SOURCE_EMITTER_CONSTANT
            )
        # ADR-0039 ruling 3: ``rank_score`` mirrors detection ``confidence``
        # until a producer relocates a ranking adjustment onto it.
        if rank_score is None:
            rank_score = confidence
        # Central-stamp evidence_lang from the src id's language slot
        # (ADR-0036: lang = everything up to the first colon; src is the
        # producer's own well-formed node) when the producer did not pass one,
        # so analyzer and linker edges carry it (WI-kuluh; ADR-0040).
        # Catalog-guarded so a non-canonical src (a hand-built ``<path>:file``
        # string) yields None rather than a bogus path-segment "language". Only the
        # validator's axis check reads it: the confidence derivation takes no
        # language, so a stamp changes no confidence value.
        if evidence_lang is None:
            cand = src.split(":", 1)[0] if ":" in src else None
            if cand is not None and cand in _known_languages_for_evidence():
                # Interned: one string per language, not one per edge.
                evidence_lang = sys.intern(cand)
        # Generate deterministic edge ID from src, dst, type, AND line
        # Line is included to ensure uniqueness for multiple call sites
        # edge_key excludes line for deduplication across passes
        edge_key = _compute_edge_key(src, dst, edge_type)
        return cls(
            id=mint_edge_id(src, dst, edge_type, line),
            edge_key=edge_key,
            src=src,
            dst=dst,
            edge_type=edge_type,
            line=line,
            confidence=confidence,
            origin=origin,
            origin_run_id=origin_run_id,
            evidence_type=evidence_type,
            evidence_lang=evidence_lang,
            is_resolved=is_resolved,
            dst_ref=dst_ref,
            derived_from=derived_from,
            confidence_source=confidence_source,
            rank_score=rank_score,
            meta=meta,
            resolved_by=resolved_by,
            resolution_score=resolution_score,
        )

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        meta: Dict[str, Any] = {
            "evidence_type": self.evidence_type,
        }
        if self.evidence_lang is not None:
            meta["evidence_lang"] = self.evidence_lang
        # Merge any additional metadata (e.g., channel for IPC edges)
        if self.meta is not None:
            meta.update(self.meta)
        # ``resolved_by`` is a field in memory but is written inside ``meta``,
        # as ``evidence_type`` is, so the published JSON keeps it under meta.
        if self.resolved_by is not None:
            meta[RESOLVED_BY_KEY] = self.resolved_by

        out: Dict[str, Any] = {
            "id": self.id,
            "edge_key": self.edge_key,
            "src": self.src,
            "dst": self.dst,
            "type": self.edge_type,
            "line": self.line,
            "confidence": self.confidence,
            "confidence_source": self.confidence_source,
            "rank_score": self.rank_score,
            "origin": self.origin,
            "origin_run_id": self.origin_run_id,
            "is_resolved": self.is_resolved,
            "meta": meta,
        }
        if self.dst_ref is not None:
            out["dst_ref"] = self.dst_ref.to_dict()
        if self.derived_from is not None:
            out["derived_from"] = self.derived_from
        # ADR-0057 §6: the provenance slot exists only on a folded edge.
        if self.attribution is not None:
            out["attribution"] = self.attribution
        if self.alternatives is not None:
            out["alternatives"] = self.alternatives
        return out

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Edge":
        """Reconstruct an Edge from its dict representation (e.g., from cached results).

        ``__post_init__`` hard-raises on empty ``origin`` /
        ``origin_run_id``. Older behavior-map JSON can carry empty values
        there and must still load, so ``LEGACY_DESERIALIZED_SENTINEL`` is
        injected to keep the Edge constructable (WI-higap). It appears only
        when reading older artifacts off disk: a source scan
        (``test_edge_provenance_invariant.py``) fails on a core module that
        stamps it.
        """
        meta = d.get("meta", {})
        # The JSON form carries the mark inside ``meta``; in memory it is the
        # field, and a meta dict that still held the key would be refused.
        resolved_by = meta.get(RESOLVED_BY_KEY)
        if RESOLVED_BY_KEY in meta:
            meta = {k: v for k, v in meta.items() if k != RESOLVED_BY_KEY}
        dst_ref_raw = d.get("dst_ref")
        return cls(
            id=d.get("id", ""),
            src=d.get("src", ""),
            dst=d.get("dst", ""),
            edge_type=d.get("type", "calls"),
            line=d.get("line", 0),
            edge_key=d.get("edge_key"),
            confidence=d.get("confidence", 0.85),
            origin=_normalize_origin(d.get("origin")) or [LEGACY_DESERIALIZED_SENTINEL],
            origin_run_id=d.get("origin_run_id") or LEGACY_DESERIALIZED_SENTINEL,
            evidence_type=meta.get("evidence_type", "ast_call_direct"),
            evidence_lang=meta.get("evidence_lang"),
            is_resolved=d.get("is_resolved", True),
            dst_ref=ExternalRef.from_dict(dst_ref_raw) if dst_ref_raw else None,
            derived_from=d.get("derived_from"),
            confidence_source=d.get("confidence_source", CONFIDENCE_SOURCE_EMITTER_CONSTANT),
            attribution=d.get("attribution"),  # ADR-0057 §6
            alternatives=d.get("alternatives"),
            rank_score=d.get("rank_score"),
            meta=meta,
            resolved_by=resolved_by,
        )


# Cap for ``Edge.meta.call_lines`` — the sibling of
# :data:`_REFERRING_PATHS_CAP`, same value for the same reason. Generated
# code can call one target hundreds of times from one function; an uncapped
# list would put that whole tail in the serialized map. Truncation is
# CONSERVATIVE for every consumer of this field: knowing fewer call sites can
# only narrow what a dataflow walk adjudicates, never broaden it (see
# ``taint._ddg_taint_reaches``, which needs a call site to seed from and a
# later one to reach). The retained set is the LOWEST ``_CALL_LINES_CAP``
# lines, so it is a deterministic function of the input, not of encounter
# order.
_CALL_LINES_CAP = 50


def mint_edge_id(src: str, dst: str, edge_type: str, line: int) -> str:
    """The edge id, derived from the four facts that locate a relationship.

    ADR-0036: an id derives from attributes. ``line`` is in the hash and
    ``edge_key`` is not, which is what lets two call sites of one
    relationship be distinct edges before ``deduplicate_edges`` collapses
    them. It is one function so the merge pass's §15 fold, which rebuilds
    ``dst`` from the stated ``ExternalRef``, re-mints by the same rule the
    producer used.

    Finalize's path relativize mints the id again from the relative
    endpoints and rewrites every citation of the old id with it
    (``finalize._remint_moved_edge_ids``): the producer's endpoints hold the
    absolute path, and an id hashed from them would name the folder the tree
    was analysed in. The boundary remap (:func:`apply_external_id_remap`)
    rewrites ``src`` / ``dst`` and keeps the id on purpose: a linker cites a
    stub edge by its id in ``derived_from`` (cgo, lua_ffi), and finalize looks
    those stubs up by ``edge.id`` after the remap. A published edge's id is
    therefore not always recomputable from its published fields; it stays
    unique, because ids that were distinct before a rewrite stay distinct.
    """
    digest = hashlib.sha256(f"{src}:{dst}:{edge_type}:{line}".encode()).hexdigest()[:16]
    return f"edge:sha256:{digest}"


def _edge_call_lines(edge: Edge) -> list[int]:
    """The call sites known for *edge*: its recorded set, else its own line.

    The single-site case deliberately carries no ``meta["call_lines"]`` key
    (see :func:`deduplicate_edges`), so "absent" has to read as ``[edge.line]``
    here rather than as "no call sites".
    """
    recorded = (edge.meta or {}).get("call_lines")
    if isinstance(recorded, list):
        return [ln for ln in recorded if isinstance(ln, int)]
    return [edge.line]


def call_meeting_lines(edge: Edge) -> "dict[int, tuple[int, ...]]":
    """For each call line of *edge*, the lines another producer's edge for
    that call can carry: the line itself, then the line of each callee token
    the site states.

    ``Edge.line`` is where a call EXPRESSION starts. A type backend places
    its edge for the same call where the callee's NAME is, and in a chain
    written over several lines those differ::

        t.Views().
            Commits().
            Press(key)      # the expression starts two lines up

    A producer that states the name's position (``meta["callee_token"]``)
    has said where its call can be met, so the two accounts are compared
    there. An edge that states no token is met on its own line only.

    A collapsed edge holds its sites' lines (``call_lines``) and their tokens
    (``callee_token_values``) as two sets, not as pairs. A token is given to
    the LAST call line at or above it: the expression that starts nearest
    above the name. That is the token's own call except when a second call of
    the same name starts between a call's first line and its name (one
    chained call nested in the receiver of another, both of one name); there
    the token is credited to the inner call's line. The count of calls met
    is the same either way; which of the two lines is reported met is not.
    A token above every call line is no site of this edge and is left out.
    """
    lines = sorted(set(_edge_call_lines(edge)))
    meeting: dict[int, list[int]] = {line: [line] for line in lines}
    meta = edge.meta or {}
    values = meta.get("callee_token_values")
    for token in values if isinstance(values, list) else [meta.get("callee_token")]:
        if not (isinstance(token, (list, tuple)) and len(token) == 2
                and isinstance(token[0], int)):
            continue
        owner = max((line for line in lines if line <= token[0]), default=None)
        if owner is not None and token[0] not in meeting[owner]:
            meeting[owner].append(token[0])
    return {line: tuple(found) for line, found in meeting.items()}


_MISSING = object()


def _per_site_values(meta: dict[str, Any], key: str) -> Optional[list[object]]:
    """The values *meta*'s call sites carry for *key*, or ``None`` if none does.

    An edge that is itself a collapse answers with its ``_values`` list, so
    :func:`apply_external_id_remap` merging two collapsed edges keeps both
    sides' sites rather than only the kept one's.
    """
    values = meta.get(f"{key}_values")
    if isinstance(values, list):
        return list(values)
    single = meta.get(key, _MISSING)
    return None if single is _MISSING else [single]


#: What an unresolved call edge states about the receiver of its call: the
#: type, the owner the site names, the class the call is written in, the
#: field it goes through, "written on the parent", and where an untyped
#: receiver came from (``receiver_origin``), whether the call is written on a
#: receiver at all (``call_construct``: ``method`` against ``function``), and
#: the producer's class of that receiver (``receiver``). Each is declared per
#: call site (``axis_meta_keys``), so on an edge that stands for sites which
#: differ the singular key is gone and ``<key>_values`` holds what each said.
RECEIVER_FACT_KEYS: tuple[str, ...] = (
    "receiver_type_hint", "receiver_type_id", "qualifier", "enclosing_class",
    "enclosing_class_id", "inherited_field_receiver", "super_receiver",
    "receiver_origin", "call_construct", "receiver",
)


def receiver_varies_by_site(meta: Optional[Mapping[str, Any]]) -> bool:
    """Do the call sites *meta*'s edge stands for differ about their receiver?

    The readers of :data:`RECEIVER_FACT_KEYS` take a missing key as a fact
    about the call: no type hint and no qualifier is a bare call, no
    ``super_receiver`` is a call on the object itself. A key missing because
    the sites DISAGREE says none of that (``get()`` folded with ``x.get()``
    is not a bare call), so such a reader asks this first and leaves the
    edge unbound: no one answer is true of every site it stands for.

    ``argument_count`` is per call site too and is not asked about here: a
    reader without a count narrows no overloads, which binds nothing new.
    """
    if not meta:
        return False
    return any(isinstance(meta.get(f"{key}_values"), list) for key in RECEIVER_FACT_KEYS)


def _absorb_per_call_site_key(
    meta: dict[str, Any], absorbed_meta: dict[str, Any], key: str,
) -> None:
    """Fold one site's value for *key* into the survivor's ``meta``.

    THE CONTRACT, and it mirrors ``call_lines`` exactly: the singular key
    survives only while every collapsed site agrees on it, so its presence
    means "true of the whole relationship". The moment two sites disagree the
    singular key is REMOVED — there is no honest single value to put there —
    and the distinct values move to ``<key>_values``. Absence of ``_values``
    therefore means "every site agreed", the way absence of ``call_lines``
    means "exactly one site".

    A SITE THAT OMITS THE KEY IS A DISAGREEMENT, not a site to skip. Adopting
    the one site that HAS a value would state it of sites that never claimed
    it, which is precisely what INV-fubag's ``call_arg_shape`` rule refuses:
    a "every argument here is a literal" proof is worthless if it was proved
    at a different line.

    AND IT IS RECORDED AS ``None`` IN ``_values`` (INV-rajak). Listing only
    the values sites HAD would lose the unstamped site between the two halves
    of this rule: an in-memory ``bufio.NewScanner`` beside a parameter scanner
    would leave ``io_target_kind_values: ['in_memory']``, every reader would
    see one unanimous non-crossing site, and the real receive and its taint
    source would vanish. ``None`` is that site, and every reader gives it the
    meaning a single unstamped call already has. Sites that ALL omit the key
    write nothing.

    ``_values`` is ABSORBING. Once written it is never collapsed back to a
    singular, even if a third site happens to repeat an earlier value — the
    relationship has already been shown to be non-uniform, and un-saying that
    would restore the falsehood.

    CAPPED at ``_CALL_LINES_CAP`` distinct values, and said out loud because a
    silent cap reads as completeness: a function with more than 50 distinct
    redirect targets keeps the first 50 by sort order. The cap cannot make a
    non-uniform relationship look uniform — the singular key is already gone by
    then, and ``None`` sorts FIRST so a truncation never drops it — so what a
    truncation costs is enumeration, never the warning.
    """
    kept_sites = _per_site_values(meta, key)
    absorbed_sites = _per_site_values(absorbed_meta, key)
    if kept_sites is None and absorbed_sites is None:
        return
    uniform = (
        not isinstance(meta.get(f"{key}_values"), list)
        and not isinstance(absorbed_meta.get(f"{key}_values"), list)
        and kept_sites == absorbed_sites
    )
    if uniform:
        return
    values: list[object] = []
    for value in (kept_sites or [None]) + (absorbed_sites or [None]):
        if value not in values:
            values.append(value)
    meta.pop(key, None)
    meta[f"{key}_values"] = sorted(
        values, key=lambda v: (v is not None, repr(v)),
    )[:_CALL_LINES_CAP]


def _absorb_call_site(kept: Edge, absorbed: Edge) -> None:
    """Union *absorbed*'s call site into *kept* — lines and per-site meta.

    Copy-on-write on ``meta`` (matching the ``referring_paths`` collapse in
    :func:`apply_external_id_remap`) so an edge whose meta dict is shared with
    another record does not gain call sites by aliasing.

    Every per-site fact is merged, not only ``line`` (INV-vukiv). The survivor
    of a collapse is the FIRST edge encountered, so a site-varying key left
    unmerged on it would report one arbitrary site's value with nothing to
    mark it partial. For example:

      bash ``redirect_target`` — ``echo a > /dev/null`` then
      ``echo "$API_KEY" > /etc/cron.d/pwned`` would survive as
      ``'/dev/null'``, so the cron-dropper would read as a write to the bit
      bucket.

      bash ``env_var`` — ``$HOME`` then ``$API_KEY`` would survive as
      ``'HOME'``, naming the harmless read and losing the secret one.

      python ``io_mode`` — ``open(p,'r')`` then ``open(p,'w')`` would survive
      as ``'r'``, and the mode gate would then eliminate the ``fs_write`` row:
      a truncating ``open(p,'w')`` would disappear once a read was added
      above it.

    ``call_arg_shape`` follows the same rule for INV-fubag's security reason —
    a false negative on a security analysis is strictly worse than the false
    positives that gate removes. The key list is the registry's
    (``per_call_site_keys``), not this function's, so the next per-site key
    someone declares is merged without editing ir.py.
    """
    lines = set(_edge_call_lines(kept)) | set(_edge_call_lines(absorbed))
    meta = dict(kept.meta or {})
    meta["call_lines"] = sorted(lines)[:_CALL_LINES_CAP]
    absorbed_meta = absorbed.meta or {}
    for key in sorted(per_call_site_keys()):
        _absorb_per_call_site_key(meta, absorbed_meta, key)
    _absorb_answered_lines(meta, absorbed_meta)
    # ``resolved_by`` is a per-call-site fact held in a FIELD: the same rule,
    # with the field standing where a singular key would. On disagreement the
    # field becomes ``None`` and the companion goes into ``meta``.
    mark = _mark_view(kept.resolved_by, meta)
    _absorb_per_call_site_key(
        mark, _mark_view(absorbed.resolved_by, absorbed_meta), RESOLVED_BY_KEY,
    )
    kept.resolved_by = mark.get(RESOLVED_BY_KEY)
    if RESOLVED_BY_VALUES_KEY in mark:
        meta[RESOLVED_BY_VALUES_KEY] = mark[RESOLVED_BY_VALUES_KEY]
    kept.meta = meta


#: ``Edge.meta`` key: what each pass said it answered on this record, pass id
#: -> ``[[line, src, dst, edge_type], ...]`` (``linkers.registry.stamp_answered``
#: writes it and says what an entry is).
ANSWERED_LINES_KEY = "answered_lines"


def union_answered_lines(
    mine: Iterable[Sequence[Any]], theirs: Iterable[Sequence[Any]],
) -> list[list[Any]]:
    """The entries of two ``answered_lines`` lists of one pass, each once, in
    one order (line, then the answering edge's fields; a ``None`` type first)."""
    both = {(e[0], e[1], e[2], e[3]) for e in [*mine, *theirs]}
    return [list(e) for e in sorted(both, key=lambda e: (e[0], e[1], e[2], e[3] or ""))]


def _absorb_answered_lines(meta: dict[str, Any], absorbed_meta: Mapping[str, Any]) -> None:
    """Keep, on the record two stubs fold into, what a pass said it answered
    on either.

    The statement is per line, so it is unioned pass by pass, never reduced
    to one value: the folded record stands for both stubs' lines, and which
    of them were answered is exactly what a reader of the record cannot work
    out afterwards (ADR-0057 section 14.1).
    """
    theirs = absorbed_meta.get(ANSWERED_LINES_KEY)
    if not isinstance(theirs, dict) or not theirs:
        return
    mine = meta.get(ANSWERED_LINES_KEY)
    merged: dict[str, list[list[Any]]] = dict(mine) if isinstance(mine, dict) else {}
    for pass_id, entries in theirs.items():
        merged[pass_id] = union_answered_lines(merged.get(pass_id, []), entries)
    meta[ANSWERED_LINES_KEY] = merged


def _absorb_same_site_key(
    meta: dict[str, Any], absorbed_meta: Mapping[str, Any], key: str,
) -> None:
    """Fold a second account of ONE call site's value for *key* into ``meta``.

    The second account is another producer's edge for the same call line, not
    another site. An account that does not state the key did not observe it
    and contributes no entry (ADR-0057 section 1): the other account's value
    is the site's. Where both state it, :func:`_absorb_per_call_site_key`
    decides: one value when they agree, both in ``<key>_values`` when they
    differ.
    """
    stated = {k: absorbed_meta[k] for k in (key, f"{key}_values") if k in absorbed_meta}
    if not stated:
        return
    if key in meta or f"{key}_values" in meta:
        _absorb_per_call_site_key(meta, dict(absorbed_meta), key)
        return
    meta.update(stated)


def _absorb_same_site(kept: Edge, absorbed: Edge) -> None:
    """Fold *absorbed*, another producer's account of *kept*'s OWN call site,
    into *kept*.

    :func:`_absorb_call_site` unions two SITES, and there a site that omits a
    per-site key disagrees with one that states it. Two producers' edges on
    one call line are one site described twice, and a producer that states
    less has not contradicted the one that states more: read as two sites,
    every key only one producer computes would lose its singular value on
    every edge both producers hold. The caller decides that the two edges are one
    site (:func:`hypergumbo_core.analyze.merge_producers._absorb_members`);
    no line is added, because there is no second site.
    """
    meta = dict(kept.meta or {})
    absorbed_meta = absorbed.meta or {}
    for key in sorted(per_call_site_keys()):
        _absorb_same_site_key(meta, absorbed_meta, key)
    mark = _mark_view(kept.resolved_by, meta)
    _absorb_same_site_key(
        mark, _mark_view(absorbed.resolved_by, dict(absorbed_meta)), RESOLVED_BY_KEY,
    )
    kept.resolved_by = mark.get(RESOLVED_BY_KEY)
    if RESOLVED_BY_VALUES_KEY in mark:
        meta[RESOLVED_BY_VALUES_KEY] = mark[RESOLVED_BY_VALUES_KEY]
    if meta != (kept.meta or {}):
        kept.meta = meta


def _mark_view(resolved_by: Optional[str], meta: Dict[str, Any]) -> dict[str, Any]:
    """An edge's mark and its companion, as the two keys the per-site rule reads."""
    view: dict[str, Any] = {}
    if resolved_by is not None:
        view[RESOLVED_BY_KEY] = resolved_by
    if RESOLVED_BY_VALUES_KEY in meta:
        view[RESOLVED_BY_VALUES_KEY] = meta[RESOLVED_BY_VALUES_KEY]
    return view


def deduplicate_edges(
    edges: list[Edge],
    *,
    remove_self_loops: bool = False,
) -> list[Edge]:
    """Deduplicate edges by edge_key (src + dst + edge_type, ignoring line).

    Multiple call sites from the same function to the same target produce
    edges with distinct ``id`` values (line-sensitive) but identical
    ``edge_key`` values (line-insensitive).  For a call graph, one edge
    per (src, dst, type) relationship is the correct model.

    **The collapsed call sites are preserved, not discarded.** When two or
    more edges share a key, the survivor gains ``meta["call_lines"]`` — the
    sorted union of every collapsed site's line, its own included. One edge
    per relationship stays the call-graph model (emitting one edge per call
    site would multiply the graph — a function calling ``fmt.Printf`` twelve
    times would contribute twelve edges — inflating every centrality and
    fan-out metric downstream), but ``edge.line`` is not the *only* recoverable site.
    ADR-0017 §4 needs this: to decide what a DDG use at line U flows into, it
    has to know which callee is called at line U, and with one line per
    relationship every call site but the first would be unrecoverable.

    A single-site edge carries NO ``call_lines`` key — absence is the contract
    for "exactly one site, and it is ``edge.line``". Emitting a one-element
    list on every edge would add a list to every edge of every behavior map
    while saying nothing ``edge.line`` does not already say.

    When *remove_self_loops* is True, also drops edges where src == dst.
    Self-loops inflate centrality without adding useful connectivity;
    common sources include visitor patterns and name collisions. A dropped
    self-loop never becomes a survivor, so it records no call sites.

    Preserves encounter order: the first edge for each key is kept.
    """
    seen: dict[str, Edge] = {}
    result: list[Edge] = []
    for edge in edges:
        key = edge.edge_key
        # Compute edge_key on-the-fly when missing (None).  Many analyzers
        # and linkers use the Edge() constructor directly instead of
        # Edge.create(), leaving edge_key unset.  Without this fallback
        # all None-keyed edges collapse to one — silently dropping edges.
        if key is None:
            key = _compute_edge_key(edge.src, edge.dst, edge.edge_type)
        kept = seen.get(key)
        if kept is not None:
            _absorb_call_site(kept, edge)
            continue
        if remove_self_loops and edge.src == edge.dst:
            continue
        seen[key] = edge
        result.append(edge)
    return result


def _compute_usage_context_id(
    path: str, start_line: int, context_name: str, position: str
) -> str:
    """Compute unique ID for a UsageContext."""
    data = f"{path}:{start_line}:{context_name}:{position}"
    return f"usage:sha256:{hashlib.sha256(data.encode()).hexdigest()[:16]}"


@dataclass
class UsageContext:
    """A context that gives semantic meaning to a symbol through its usage.

    Captures how a symbol is used (passed to a function, stored in a data structure,
    exported from a file) rather than how it's defined (decorators, base classes).

    This enables YAML pattern matching for call-based frameworks (Django, Express, Go)
    where route handlers are registered via function calls rather than decorators.

    Attributes:
        id: Unique identifier for this usage context
        kind: How the surrounding source code references this symbol — either
            as a syntactic construct (``call``, ``macro``) or as a semantic
            role (``export``, and ``library_export``: a package entry point's
            default or named export, js_ts.py, read by
            frameworks/library-exports.yaml). The field mixes the two axes;
            it is kept as one because every value still sits on exactly one
            of them. ``macro`` has NO producer today (qt.yaml's two macro
            rules wait on one). The Literal is not enforced at runtime, so
            ``test_usage_context_kinds`` fails when a producer emits a value
            this Literal lacks (WI-daruz).
            Re-evaluation triggers: (a) a value that fits neither construct
            nor role; (b) a consumer needing per-axis filtering; (c) a bug
            where the single picked value hides a cross-axis signal a
            consumer needs. See the WI-gatuh-ruvar audit thread.
        context_name: Name of the function called, var defined, file exported from, etc.
        symbol_ref: ID of the symbol being used (None if inline/anonymous handler)
        position: Where in the context the symbol appears (e.g., "args[1]", ":get", "default")
        metadata: Context-specific data (args, kwargs, receiver, etc.)
        path: File where this usage occurs
        span: Source location of the usage

    Example (Django URL pattern):
        UsageContext(
            kind="call",
            context_name="path",
            symbol_ref="python:views.py:10-15:list_users:function",
            position="args[1]",
            metadata={"args": ["/users/", "views.list_users"]},
            ...
        )
    """

    id: str  # axis: identity
    kind: Literal["call", "export", "library_export", "macro"]  # axis: bounded-enum
    context_name: str  # axis: free-text — name of the function call or export name from source; consumers display/lookup, never branch on the value itself.
    symbol_ref: Optional[NodeId]  # axis: identity  (None for inline handlers — lambdas, blocks)
    position: str  # axis: free-text — positional descriptor like "args[1]", ":get", "default"; consumer-facing display string parsed by humans, not branched on by code.
    metadata: Dict[str, Any]
    path: str  # axis: free-text — filesystem path; consumers display/sort/group, never branch on the value itself.
    span: Span

    @classmethod
    def create(
        cls,
        kind: Literal["call", "export", "library_export", "macro"],
        context_name: str,
        position: str,
        path: str,
        span: Span,
        symbol_ref: Optional[NodeId] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> "UsageContext":
        """Create a UsageContext with auto-generated ID."""
        ctx_id = _compute_usage_context_id(path, span.start_line, context_name, position)
        return cls(
            id=ctx_id,
            kind=kind,
            context_name=context_name,
            symbol_ref=symbol_ref,
            position=position,
            metadata=metadata if metadata is not None else {},
            path=path,
            span=span,
        )

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "id": self.id,
            "kind": self.kind,
            "context_name": self.context_name,
            "symbol_ref": self.symbol_ref,
            "position": self.position,
            "metadata": self.metadata,
            "path": self.path,
            "span": self.span.to_dict(),
        }


def is_external_boundary(symbol_or_dict: Any) -> bool:
    """True iff *symbol_or_dict* is a synthetic external-boundary node.

    Boundary nodes are minted by :func:`create_boundary_nodes` for every
    edge endpoint that doesn't resolve to a real Symbol (stdlib calls,
    npm imports, third-party constructors). They carry
    ``meta.external_boundary == True`` regardless of how they were
    serialized — so this helper accepts either a live :class:`Symbol`
    instance (in-memory pipeline) or a JSON-loaded dict (consumers that
    rehydrate ``behavior_map["nodes"]`` from disk).

    Centralized here so consumers (sketch / compact / search /
    dead-code-maybe / explain) all use the same predicate rather than each
    hand-writing ``not (s.meta and s.meta.get("external_boundary"))``.
    """
    if isinstance(symbol_or_dict, Symbol):
        meta = symbol_or_dict.meta
    else:
        meta = symbol_or_dict.get("meta") if isinstance(symbol_or_dict, dict) else None
    return bool(meta and meta.get("external_boundary"))


# Cap for ``Edge.meta.referring_paths`` — the per-reference-site path
# slots preserved when src-side dedupe collapses N edges into one. 50 is
# arbitrary but large enough to retain attribution on virtually any
# real-world repo.
#
# No file-kind collapse target exists: dangling file-id srcs get a real file
# Symbol (WI-ramuv), and ``_dedupe_key`` keeps the path for the few that
# remain (INV-rozob), so each such file keeps its own node.
_REFERRING_PATHS_CAP = 50


def sanitize_id_name_segment(name: str) -> str:
    """Colon-free ``{name}`` slot for a canonical symbol id (ADR-0036 Ruling 1).

    A literal ``':'`` in the name slot would push the id past its five anchored
    segments and defeat the from-both-ends round-trip parser, so colons are
    sanitized ``':' -> '.'`` (the round-trip is documented-lossy — full fidelity
    lives in ``Symbol.name``), e.g. the synthetic linker stand-ins whose name
    folds a protocol address — message-queue ``kafka:publish:topic`` →
    ``kafka.publish.topic`` (WI-vuzaf Pattern A). (A Maven dependency is
    named by its artifactId; its ``groupId:artifactId`` coordinate is its
    ``qualified_name`` and is not in the slot.)

    :func:`analyze.base.make_symbol_id` applies this to every name slot
    (WI-sikar), so calling it explicitly is not required for correctness.
    Producers keep doing so where it documents intent, and the substitution is
    idempotent.

    LIVES HERE, not in ``analyze.base`` (INV-divuf): ``ir`` mints boundary
    ids too (:func:`_canonical_external_id`) and ``analyze.base`` imports from
    ``ir``, so a copy on the ``ir`` side would be a second home for one rule,
    and the two could drift apart. ``analyze.base`` re-exports it.
    """
    return name.replace(":", ".")


#: ADR-0036 Ruling 3's path sentinel: an external pseudo-symbol with no file
#: anchor. A boundary node's ``Symbol.path``, and its id's path slot when the
#: reference stated no module.
NO_ANCHOR_PATH = "<external>"


def _canonical_external_id(language: str, path: str, name: str) -> NodeId:
    """Canonical id for a deduplicated boundary Symbol (WI-fozoh; ADR-0036 Ruling 2).

    The kind slot is fixed at ``external_symbol`` — the boundary node's own
    ``Symbol.kind`` — per ADR-0036 Ruling 2 (kind-slot purity: the slot is a
    denormalized copy of ``node.kind``, never use-site reference syntax, a
    framework role, or a resolution status). The originating reference syntax
    (``unresolved`` / ``attribute`` / ``module`` / ...) is preserved on
    ``Symbol.meta['reference_syntax']`` by the caller.

    Format mirrors :func:`make_symbol_id` so downstream tooling parses it
    consistently. The path slot carries semantic identity for every kind —
    module name for imports, qualified path for unresolved calls, and the
    importing file for a ``make_file_id`` pseudo-id; see :func:`_dedupe_key`
    for why that last case keeps its path (INV-rozob).

    THE NAME SLOT IS SANITIZED, the id's half of ADR-0036 Ruling 1: names
    containing ``:`` fold to ``.`` because the id is a location-addressed KEY
    and the slot is colon-free by rule. The caller passes the FULL-FIDELITY
    name (``meta['callee_name']``, INV-divuf) so that two objc selectors which
    both parse to '' stay distinct in the dedupe key — but handing that name
    to the id unsanitized mints ``rust:external:0-0:Vec::with_capacity:...``
    and ``objc:external:0-0:writeToFile:atomically::...``, which the
    ``id_format`` validator correctly rejects (``double_colon_separator``,
    INV-sadiv). Full fidelity lives on ``Symbol.name``, which is
    exactly the split Ruling 1 prescribes — lossy key, lossless field.

    NO SLOT IS EMPTY (WI-sagur). An empty PATH is a legitimate input: a
    reference that states no module (an ``ExternalRef`` whose module path is
    empty abstains, :func:`stated_module_of`). ADR-0036 Ruling 3 rules the
    sentinel for exactly that, anchored at this factory: ``<external>``, an
    external pseudo-symbol with no file anchor. So the slot is repaired, not
    refused: a refusal here, in finalize, would abort the user's whole run for
    one reference. An empty NAME names nothing and Ruling 3 rules no sentinel
    for the name slot, so it is refused (``ValueError``); the one production
    caller, :func:`create_boundary_nodes`, never passes one (it falls back to
    the endpoint as written). Only the id is repaired: the stable id hashes
    the dedupe key as it was read (:func:`_canonical_external_stable_id`), so
    no stable id moves.
    """
    if not name:
        raise ValueError(
            f"boundary id for {language}:{path!r} has an empty name slot; "
            "ADR-0036 rules no name sentinel, so the caller supplies a name"
        )
    return NodeId(
        f"{language}:{path or NO_ANCHOR_PATH}:0-0:"
        f"{sanitize_id_name_segment(name)}:external_symbol"
    )


_SYNTHETIC_SPAN = "0-0"


def validate_symbol_id_format(symbol_id: str) -> Optional[str]:
    """Validate a symbol id against the dual-shape format spec.

    Returns ``None`` if the id is well-formed, or a string describing
    the first violation. Used by callers that want to assert IDs they
    receive are well-formed (load-time checks) and by property tests
    that exercise analyzer output.

    The two valid shapes are documented in ``docs/hypergumbo-spec.md``
    §6 Identity field semantics:

    - **File-path shape** ``{lang}:{file}:{N-M}:{name}:{kind}`` — slot 2
      is a literal repo-relative path. Hyphens, slashes, and arbitrary
      directory names are all permitted because they reflect on-disk
      reality. Span is non-``0-0`` (real ``start-end`` lines, or the
      whole-file sentinel ``1-1``).
    - **Module-hint shape** ``{lang}:{module_hint}:0-0:{name}:{kind}``
      — slot 2 is a dotted-module-form qualifier in the language's
      import vocabulary. Span is ``0-0``.

    A ``0-0``-span id whose slot-2 qualifier carries filesystem
    segments (``packages.``, ``.src.``) or — for Python — an embedded
    hyphen indicates an analyzer derivation bug: the producer fell
    through from "resolve to a real source root" to "stringify the
    file path as if it were a module name" (WI-davan). That is the
    only class of malformation this validator rejects; other ID
    irregularities pass through silently.

    Slot 2 may itself contain colons (e.g. ``dart:dart:io:0-0:…``
    where the path is ``dart:io``); the parse uses the trailing
    span/name/kind triple to identify the boundary, matching
    :func:`_parse_dangling_id`.
    """
    parts = symbol_id.split(":")
    if len(parts) < 5:
        return None
    # ``parts[-3]`` IS CORRECT HERE; do not span-anchor this parse
    # (INV-divuf). Per ADR-0036 Ruling 1 the NAME slot is
    # colon-free by rule — ``sanitize_id_name_segment`` folds ``:`` to ``.``
    # and ``make_symbol_id`` applies it to every name slot — so on a WELL-FORMED
    # id ``parts[-3]`` is the span. On a MALFORMED one it is not, and that is
    # the signal: ``_classify_id_format_problem`` reports ``colon_in_name_slot``
    # precisely because the right-anchored slots shifted. Locating the span
    # "correctly" on a malformed id makes it parse clean and silences that
    # diagnosis (INV-dulah).
    span = parts[-3]
    if span != _SYNTHETIC_SPAN:
        return None
    language = parts[0]
    slot2 = ":".join(parts[1:-3])
    if "packages." in slot2 or ".src." in slot2:
        return (
            f"module-hint qualifier {slot2!r} in {symbol_id!r} contains "
            f"filesystem segments ('packages.' or '.src.') — derivation bug "
            f"(see WI-davan)"
        )
    if language == "python" and "-" in slot2:
        return (
            f"python module-hint qualifier {slot2!r} in {symbol_id!r} contains "
            f"a hyphen — invalid Python identifier (see WI-davan)"
        )
    return None


def _canonical_external_stable_id(
    language: str, path: str, name: str,
) -> StableId:
    """Stable cross-run identity for a boundary Symbol.

    Identity is a function of the dedupe key ``(language, path, name)``
    (``path`` is the dangling id's path slot for every kind, file-id
    pseudo-ids included; see :func:`_dedupe_key`), except that a C / C++
    external reached only by calls has ``path`` ``external``: its slot named
    the call site's headers, not the target (INV-mujov, ruling C4). Per ADR-0036
    Ruling 2 the kind slot is uniformly ``external_symbol`` and does not
    participate in boundary identity. Two runs against equivalent code produce
    the same stable_id for the same logical boundary.
    """
    payload = f"external:{language}:{path}:{name}"
    return StableId(STABLE_ID_PREFIX + hashlib.sha256(payload.encode()).hexdigest()[:16])


def _span_token_index(parts: list[str]) -> Optional[int]:
    """Index of the ``N-M`` span token in a colon-split symbol id, or ``None``.

    THE ONE SPAN ANCHOR (INV-divuf). The span is the only slot that can be
    located without assuming any OTHER slot is colon-free, which is why every
    correct parse in this module is anchored on it; :func:`symbol_path_slot`
    and :func:`symbol_name_slot` share this one home for it.
    :func:`validate_symbol_id_format` does NOT use it: it keeps ``parts[-3]``
    deliberately (INV-divuf), because on a malformed id the shifted
    right-anchored slot is the ``colon_in_name_slot`` signal.

    Returns ``None`` when no span token is present (a hand-built or older id
    such as ``just:examples/screenshot.just:6:build:recipe`` carries a bare
    line number), which is the caller's cue to fall back to the
    right-anchored parse.
    """
    for idx in range(1, len(parts) - 1):
        token = parts[idx]
        if "-" in token and token.replace("-", "").isdigit():
            return idx
    return None


def symbol_path_slot(symbol_id: str) -> str:
    """THE path-slot parse for ``{lang}:{path}:{span}:{name}:{kind}`` ids.

    RIGHT-ANCHORED, because per ADR-0036 (D1a) the path slot is the one
    colon-TOLERANT slot in the grammar while lang/span/name/kind are colon-free.
    So the last three tokens are span/name/kind and everything between the
    language and that suffix is the path — ``dart:dart:io:0-0:module:module``
    has path ``dart:io``, and ``rust:std::fs:0-0:write:external_symbol`` has
    path ``std::fs``.

    THIS IS A CHOKEPOINT: ``_extract_path_slot``, :func:`_parse_dangling_id`,
    ``taint._extract_callee_module`` and ``verify_claims._symbol_path_slot`` all
    route here, so none of them parses the path as ``parts[1]``.

    That naive form is not merely untidy. Every module in Rust's I/O catalogue
    is a ``::`` path, so ``parts[1]`` truncates each to its crate (``std``);
    ``_module_matches('std::fs', 'std')`` is False; and ``_lookup_named_entry``
    treats a present-but-mismatched module as a REJECTION rather than a
    degrade. The net effect is inverted: an edge naming ``std::fs`` would be
    refused while an edge carrying no module at all matched.

    ANCHORED ON THE SPAN, not on slot count (INV-fokik). The right-anchored form
    ``parts[1:-3]`` is correct only while the grammar's colon-free-name rule
    actually holds in the data. The id factories enforce it; an id read from an
    older map or built by hand need not obey it, and can be DOUBLE-SPAN —
    ``rust:external:0-0:Stdio:0-0:null:external_symbol`` — for which
    ``parts[1:-3]`` yields ``external:0-0:Stdio``. That string is not in
    ``taint._UNRESOLVED_MODULE_PLACEHOLDERS``, so ``_lookup_named_entry`` would
    compare it as a real module name, match nothing, and DROP THE FINDING
    SILENTLY. Locating the ``\\d+-\\d+`` span token instead is right on both
    populations, and it agrees with :func:`symbol_name_slot`, which anchors on the
    span the same way.

    FAILS SAFE BY CHOICE. A malformed id has no true path slot, so the question is
    only which wrong answer to give: ``external`` degrades to short-name matching
    plus the F3 gate, while ``external:0-0:Stdio`` rejects everything in silence.

    Falls back to the right-anchored parse when there is no span token at all
    (``just:examples/screenshot.just:6:build:recipe`` — a bare line number),
    because right-anchoring is correct there and returning "" would discard a
    real path.

    Returns ``""`` for anything with fewer than five colon-separated parts —
    an unparseable id is not evidence, and every caller treats "" as "no path
    information" rather than as a path.
    """
    parts = symbol_id.split(":") if symbol_id else []
    if len(parts) < 5:
        return ""
    idx = _span_token_index(parts)
    if idx is not None:
        return ":".join(parts[1:idx])
    return ":".join(parts[1:-3])


def symbol_name_slot(symbol_id: str) -> str:
    """THE name-slot parse for ``{lang}:{path}:{span}:{name}:{kind}`` ids.

    The companion to :func:`symbol_path_slot` (INV-fokik). The path and name
    parses must both be span-anchored: taking "everything after the first three
    fields" as the name assumes the PATH slot is colon-free, and on
    ``rust:std::fs:0-0:write:external_symbol`` yields ``fs:0-0:write``, so every
    Rust sink would miss its catalogue row before the module hint could matter —
    silently.

    Anchored on the span for the same reason the path parse is: it is the only
    anchor that survives colons on EITHER side. Everything between the span token
    and the trailing kind is the name, so a colon-bearing objc selector
    (``writeToFile:atomically:``) is returned whole rather than truncated at its
    first colon.

    ``taint._extract_callee_name`` and ``io_boundary._extract_callee_name`` both
    delegate here, so the two consumers cannot parse one id differently.

    Falls back to the second-to-last token when there is no span token, and returns
    ``""`` for anything with fewer than five parts — matching
    :func:`symbol_path_slot`'s contract, where "" means "no name information".
    """
    parts = symbol_id.split(":") if symbol_id else []
    if len(parts) < 5:
        return ""
    idx = _span_token_index(parts)
    if idx is not None:
        return ":".join(parts[idx + 1:-1])
    return parts[-2]


def callee_name_of(
    dst: str,
    *,
    meta: Optional[Dict[str, Any]] = None,
    dst_ref_name: Optional[str] = None,
) -> str:
    """THE callee-name read for an edge, in one place (INV-difud).

    Three sources carry the name and they are not equally faithful, which is
    why the order is the rule and not a preference:

    1. ``meta['callee_name']`` — the LOSSLESS home ``make_unresolved_edge``
       stamps on every unresolved-external edge. ADR-0036 Ruling 1 makes the
       id's name slot deliberately lossy and says in as many words that a
       consumer needing the exact name must never re-derive it from the id.
    2. ``dst_ref.name`` — structured and equally lossless, but the ref is
       withheld when the module is the ``external`` sentinel (WI-huzuv), so it
       is absent on precisely the edges whose name is hardest to recover.
    3. :func:`symbol_name_slot` — the id, span-anchored so a colon-bearing
       objc selector survives (INV-fokik). ``""`` means "no name information",
       and that is returned rather than the raw id: a name that cannot be read
       must not compare equal to one that can.

    Readers route through this one function so the order cannot drift between
    them. It matters: ``same_site.stub_callee_name`` is the callee half of
    ADR-0057 §14's supersession key, compared against a lossless
    ``Symbol.name``, so a reader that skipped 1 or parsed the id positionally
    (``parts[-2]``) would return the escaped form of a name whose id slot
    turned ``::`` into ``..``, and silently MISS a demotion.
    """
    stamped = (meta or {}).get("callee_name")
    if isinstance(stamped, str) and stamped:
        return stamped
    if dst_ref_name:
        return dst_ref_name
    return symbol_name_slot(dst)


def stated_module_of(edge: "Edge") -> Optional["ExternalRef"]:
    """THE read of "does this edge STATE its target's module?" (§15.1).

    Returns the edge's COMPLETE external key, or ``None`` when it abstains.
    The abstention is signalled positively by ``dst_ref is None``, never
    inferred from the ``dst`` string — whose module segment carries the
    ``external`` sentinel that ADR-0051's ``MODULE_KEY_AXIOM`` defines as not
    a marker for the absence of an answer. An ``ExternalRef`` with an empty
    module path states nothing either, and is neither partial nor complete.

    Two rules turn on this one fact and they must not drift: §15's fold
    absorbs a PARTIAL key into a complete one, and §14 supersedes only a
    PARTIAL stub (a complete one contradicts rather than abstains, which §11
    makes two edges), so both read it here (INV-difud).
    """
    ref = edge.dst_ref
    if ref is None or not ref.module_path:
        return None
    return ref


def callee_tokens(edge: "Edge") -> "Optional[list[tuple[int, int]]]":
    """The callee token of every call site ``edge`` stands for
    (``meta["callee_token"]``, or ``callee_token_values`` on a record that
    stands for several), or ``None`` when one of them states none: a site
    without a token cannot be asked about."""
    meta = edge.meta or {}
    values = meta.get("callee_token_values")
    raw: Iterable[object] = values if isinstance(values, list) else [meta.get("callee_token")]
    tokens: "list[tuple[int, int]]" = []
    for value in raw:
        if not (isinstance(value, list) and len(value) == 2
                and all(isinstance(part, int) for part in value)):
            return None
        tokens.append((value[0], value[1]))
    return tokens


def target_module_slot(dst: str, dst_ref: Any = None) -> str:
    """THE read of the module an edge names for its target: ``dst_ref`` first.

    ``dst_ref`` is the edge's own structured target (ADR-0037), an
    :class:`ExternalRef` or its serialized dict; the dst id's path slot
    (:func:`symbol_path_slot`) answers only when the ref is absent or states
    no module. Outside the C / C++ call case below the two name the same
    module, so preferring the ref changes no answer there.

    They part on purpose for a C / C++ call (INV-mujov, ruling C4): the
    external node is keyed by (language, name), so its id says ``external``,
    while each edge's ref keeps the headers ITS file can see. A reader of the
    id would take every such call for one with no module.
    """
    if isinstance(dst_ref, ExternalRef):
        module = dst_ref.module_path
    elif isinstance(dst_ref, dict):
        module = dst_ref.get("module_path")
    else:
        module = None
    if isinstance(module, str) and module:
        return module
    return symbol_path_slot(dst)


#: The languages whose unresolved CALL names its call site's candidate homes in
#: the module slot, not its target's (INV-mujov, ruling C4): c.py and cpp.py
#: stamp every header the calling file can see (the module-key axis's
#: ``disjunction`` notion). CUDA writes the ``external`` sentinel and objc a
#: receiver class, which name the target.
_CALL_SITE_HOME_LANGUAGES: Final[frozenset[str]] = frozenset({"c", "cpp"})

#: The module slot of a stand-in whose module is not known (ADR-0037), the
#: value ``make_unresolved_edge`` writes and ``edge_target.UNKNOWN_MODULE``
#: names (that module imports this one, so the value is restated here).
_EXTERNAL_MODULE_SENTINEL: Final[str] = "external"


def _names_call_site_homes(edge: "Edge") -> bool:
    """Does *edge*'s module slot describe its CALL SITE rather than its target?

    True for a call-family edge (``calls`` / ``instantiates``) whose dst is a
    C or C++ id. Its module is "any header this file can see", so it is
    evidence about the call, carried on ``dst_ref``, and no part of which
    external the call reaches. An ``imports`` edge names the header itself and
    a ``module_attr_ref`` its namespace: those slots ARE the target.
    """
    return module_slot_lists_call_site_homes(edge.edge_type, edge.dst)


def module_slot_lists_call_site_homes(edge_type: str, dst: str) -> bool:
    """:func:`_names_call_site_homes` for a reader that holds the two fields,
    not the record (a serialised edge): the same answer from the same test."""
    return (
        edge_type in call_family_edge_types()
        and dst.split(":", 1)[0] in _CALL_SITE_HOME_LANGUAGES
    )


def _extract_path_slot(symbol_id: str) -> Optional[str]:
    """Extract the ``path`` slot, or ``None`` for a malformed id.

    Delegates to :func:`symbol_path_slot`; the ``Optional`` return is kept
    because :func:`apply_external_id_remap` branches on ``None`` to decide
    whether to record ``meta['referring_paths']`` at all, and "" is a value it
    would happily store.
    """
    slot = symbol_path_slot(symbol_id)
    return slot if slot else None


def _parse_dangling_id(dangling_id: str) -> tuple[str, str, str, str]:
    """Parse ``{lang}:{path}:{span}:{name}:{kind}`` into its components.

    The path slot may itself contain colons (e.g. dart imports like
    ``dart:dart:io:0-0:module:module`` where path = ``dart:io``), so the
    path half delegates to :func:`symbol_path_slot` rather than repeating
    that parse.

    Returns ``(language, path, name, kind)``. Falls back to safe defaults
    when the id has fewer than 5 colon-separated parts, and the ``<unknown>``
    path sentinel there is load-bearing: ``_derive_dst_ref_from_id`` branches
    on that exact value to decline building a fabricated ``ExternalRef``
    (WI-huzuv), so it must NOT be folded into ``symbol_path_slot``'s "".
    """
    parts = dangling_id.split(":")
    if len(parts) < 5:
        # Non-standard id — keep whatever we can.
        language = parts[0] if parts else "unknown"
        name = parts[-2] if len(parts) >= 2 else dangling_id
        kind = parts[-1] if parts else "external_symbol"
        return language, "<unknown>", name, kind
    return parts[0], symbol_path_slot(dangling_id), parts[-2], parts[-1]


def _dedupe_key(
    language: str, path: str, name: str, kind: str,
) -> tuple[str, str, str]:
    """Compute the dedupe key for an external boundary group.

    The path slot is meaningful for EVERY kind — module name for imports,
    qualified submodule for unresolved calls, and (INV-rozob) the importing
    FILE for a ``make_file_id`` pseudo-id — so it is kept in the key and
    distinct logical externals stay distinct.

    ``kind="file"`` gets NO special case. Its path is not "a per-reference
    filesystem path with no semantic identity" — the path IS the identity: it
    names the file that did the importing, and it is the only thing a reader
    can open. Discarding it would mint
    ``{lang}:<external>:0-0:file:external_symbol`` — no path, span ``0-0`` —
    and because ``make_file_id`` puts the literal ``"file"`` in the name slot,
    EVERY such file in a language would land on that one id. A consumer could
    neither confirm nor refute an edge anchored there, and a taint flow seeded
    from one would name no place.

    WHICH FILES REACH HERE: few, in the CLI pipeline.
    ``synthesize_file_symbols_for_dangling_edges`` mints a real
    ``kind="file"`` Symbol for analyzer-emitted file ids (WI-ramuv), and the
    tier filter removes a removed file's edges along with it (INV-saruf). What
    remains is an edge whose file Symbol was removed by a step that kept the
    edge; keeping the path names that file instead of folding it onto a
    shared id. Whether such an edge should exist is the remover's decision,
    not this key's.

    ``kind`` is accepted but is **not** part of the returned key —
    ADR-0036 Ruling 2 makes the boundary id kind-slot uniformly
    ``external_symbol``, so boundary identity is ``(language, path, name)``
    only. Two references to the same external via different use-site syntaxes
    therefore collapse to one node.
    """
    return (language, path, name)


def _spells_its_id(key: tuple[str, str, str]) -> bool:
    """Whether the boundary id of *key* writes its path and name unchanged.

    False when :func:`_canonical_external_id` repairs or folds a slot of it:
    an empty path (``<external>``), an empty name, or a ``:`` in the name.
    """
    _language, path, name = key
    return bool(path) and bool(name) and sanitize_id_name_segment(name) == name


def create_boundary_nodes(
    symbols: List[Symbol],
    edges: List[Edge],
    dependency_manifest: Any = None,
    origin_run_id: str = "",
    ecosystem_classifier: "Optional[Callable[[str, str], Optional[str]]]" = None,
) -> tuple[List[Symbol], Dict[str, NodeId]]:
    """Create boundary nodes for dangling edge endpoints, with cross-run identity.

    After all analyzers and linkers have run, some edges point to IDs
    that don't exist as symbols (calls to Go stdlib functions, imports
    of npm packages, references to Java standard library classes,
    ``make_file_id`` import-edge srcs of files whose Symbol was removed…).
    Rather than leaving these as dangling edges that break slice traversal, this
    function creates synthetic "boundary" nodes that mark where the
    analyzed codebase ends.

    Three effects on a boundary node's identity (WI-fozoh):

    * **Cross-run identity.** Every boundary Symbol gets a non-null
      ``stable_id`` and ``display_label`` (ADR-0032 typed sibling
      field) derived from its dedupe key, so
      consumers (sketch / slice / cross-run diff) can group and
      compare boundary nodes the same way stable_ids (ADR-0035) work for
      first-party symbols.
    * **Path-slot identity for every kind.** Every external, file-id
      pseudo-ids included, keeps its full path-slot identity in the
      dedupe key (INV-rozob; see :func:`_dedupe_key`, which does not
      collapse ``kind="file"`` ids), so two distinct modules with the
      same exported name (e.g. ``urllib.request.urlopen`` vs
      ``urllib.parse.urlopen``) stay distinct boundaries. Only ids
      sharing one ``(language, path, name)`` merge.
    * **A C / C++ call's headers are not its target's identity** (INV-mujov,
      ruling C4). c.py and cpp.py write every header the calling file can see
      into an unresolved call's module slot, so that slot describes the CALL
      SITE. An external reached only by C / C++ ``calls`` / ``instantiates``
      edges (:func:`_names_call_site_homes`) is keyed with the ``external``
      sentinel, one node per (language, name); each edge keeps its headers on
      ``dst_ref``, where :func:`target_module_slot` reads them. Imports and
      namespace attribute references name the target and keep their path.

    Every boundary node is tier 3 (ADR-0041 §1/§2); the manifest's
    direct/transitive/undeclared relationship is stamped as
    ``meta["directness"]`` instead of promoting a node to tier 2.

    Args:
        symbols: All extracted symbols from analyzers and linkers.
        edges: All edges (after deduplication).
        dependency_manifest: Optional DependencyManifest from
            supply_chain.py. When provided, boundary nodes for
            languages with a manifest parser (go, java, kotlin, python,
            elixir, javascript, typescript) get a ``meta["directness"]``
            stamp from ``DependencyManifest.directness_for`` whenever it
            can tell; a manifest-resolved package also gets
            ``ecosystem="third_party"`` when the stdlib catalog is silent.

    Returns:
        Tuple ``(boundary_symbols, id_remap)``.

        * ``boundary_symbols``: list of new boundary Symbols (one per
          dedupe-key group, sorted by id for determinism).
        * ``id_remap``: ``{original_dangling_id: canonical_id}`` mapping.
          Callers MUST apply this to every edge's ``src`` / ``dst`` via
          :func:`apply_external_id_remap` before serialization, or the
          graph will contain edges pointing at the original (now-absent)
          dangling ids. Only ids whose canonical form differs are
          remapped — e.g. a kind slot normalized to ``external_symbol``
          (ADR-0036 Ruling 2), a sanitized name slot, or two use-site
          syntaxes of one ``(language, path, name)`` merging.

        Does NOT modify the input lists.
    """
    symbol_ids = {sym.id for sym in symbols}
    # Collect unique dangling targets (both src and dst). Also build a
    # ``dangling_id → ExternalRef`` lookup so the parsing step below can
    # prefer the structured form over the legacy colon-split heuristic
    # (WI-tihup). Producers that populate ``Edge.dst_ref`` bypass the
    # string parse entirely, so a colon-bearing name cannot be misread.
    dangling_ids: set[str] = set()
    dangling_refs: Dict[str, ExternalRef] = {}
    # ADR-0036 Ruling 1: the id's name slot is LOSSY BY DESIGN, so when no
    # structured ref is available the parse below cannot recover the real name.
    # ``meta['callee_name']`` is the lossless home the ruling designates; it is
    # read here so a synthesised boundary node is not left nameless. Without it
    # an objc selector — which ENDS in a colon, making the id's second-to-last
    # token the EMPTY STRING — would yield ``objc:external:0-0::external_symbol``
    # with ``name=''``, and every such selector in the run would collapse onto
    # that one node (INV-divuf, WI-nakut).
    dangling_callee_names: Dict[str, str] = {}
    # INV-mujov, ruling C4: a dst reached ONLY by edges whose module slot names
    # the call site's headers is keyed by (language, name); one reference that
    # states the module as the target's (an import, a namespace attribute)
    # keeps it in the key.
    call_site_home_dsts: set[str] = set()
    target_module_dsts: set[str] = set()
    for edge in edges:
        if edge.src not in symbol_ids:
            dangling_ids.add(edge.src)
        if edge.dst not in symbol_ids:
            dangling_ids.add(edge.dst)
            (call_site_home_dsts if _names_call_site_homes(edge)
             else target_module_dsts).add(edge.dst)
            if edge.dst_ref is not None:
                # First writer wins — multiple edges can share a dst id
                # but the ref is identity, so any consistent ref is fine.
                dangling_refs.setdefault(edge.dst, edge.dst_ref)
            callee = (edge.meta or {}).get("callee_name")
            if isinstance(callee, str) and callee:
                dangling_callee_names.setdefault(edge.dst, callee)

    # An empty endpoint names nothing: no node is minted for it. Minting one
    # would yield ``:<unknown>:0-0::external_symbol``, with empty language and
    # name (history: WI-sagur).
    dangling_ids.discard("")
    if not dangling_ids:
        return [], {}

    # Group dangling ids by dedupe key ``(language, path, name)``; every kind,
    # file-id pseudo-ids included, keeps its path-slot identity.
    groups: Dict[tuple[str, str, str], List[str]] = {}
    group_ref_kinds: Dict[tuple[str, str, str], set[str]] = {}
    # The name the id and ``Symbol.name`` carry when the key's name is empty
    # (WI-sagur): the factory refuses an empty name slot, and ADR-0036 rules no
    # name sentinel, so it is the next name the endpoint holds -- the written
    # name slot under an ExternalRef without a name, else the endpoint as the
    # producer wrote it. The KEY keeps the empty name, so the stable id does
    # not move. Equal to the key's name whenever that is not empty.
    group_names: Dict[tuple[str, str, str], set[str]] = {}
    for dangling_id in dangling_ids:
        ref = dangling_refs.get(dangling_id)
        if ref is not None:
            # WI-tihup: structured ref bypasses the colon-split heuristic.
            # ``kind`` is fixed at "unresolved" for ExternalRef-bearing
            # edges (the producer convention).
            language, path, name, kind = (
                ref.lang, ref.module_path, ref.name, "unresolved",
            )
        else:
            language, path, name, kind = _parse_dangling_id(dangling_id)
            # Prefer the lossless home over the lossy slot (ADR-0036 R1). This
            # feeds ``_dedupe_key`` as well as the node's ``name``, so it is
            # what keeps two selectors that both parse to '' distinct.
            lossless = dangling_callee_names.get(dangling_id)
            if lossless:
                name = lossless
        if dangling_id in call_site_home_dsts and dangling_id not in target_module_dsts:
            # The headers stay on each edge's dst_ref; the node is the name's.
            path = _EXTERNAL_MODULE_SENTINEL
        key = _dedupe_key(language, path, name, kind)
        groups.setdefault(key, []).append(dangling_id)
        group_names.setdefault(key, set()).add(
            name
            or dangling_callee_names.get(dangling_id)
            or _parse_dangling_id(dangling_id)[2]
            or dangling_id
        )
        # ADR-0036 Ruling 2: retain the use-site reference syntax so it can be
        # stamped on ``meta.reference_syntax``; the id kind-slot is uniform.
        group_ref_kinds.setdefault(key, set()).add(kind)

    boundary_nodes: List[Symbol] = []
    id_remap: Dict[str, NodeId] = {}
    zero_span = Span(start_line=0, end_line=0, start_col=0, end_col=0)

    # The boundary ``language`` (WI-muzuf) is whatever ``_parse_dangling_id`` /
    # ``ExternalRef.lang`` yielded, which a malformed producer can leave as a
    # non-language — a bare import path (``../Governor.sol`` from a Solidity
    # ``import``) parses via the <5-part fallback to language=the-path, and
    # manifest producers can stuff a build-tool label (``gradle``) into the lang
    # slot. Normalize the language FIELD to a registered language or None (the
    # axis allows None) so external symbols never pollute the language axis
    # (axis_conformance). The id / stable_id / display_label keep the raw parsed
    # value — the id lang-slot cleanup is a separate concern (INV-dulah /
    # WI-zugob). Lazy import breaks the catalog<->ir cycle; ``ensure_discovered``
    # is cached after the first call (a no-op in the run pipeline).
    from .catalog import all_known_languages

    known_languages = all_known_languages()

    # One id, one node. Two keys can mint one id: the factory spells an empty
    # path slot ``<external>`` (WI-sagur), and it folds ``:`` in a name to
    # ``.``. The node goes to the key that spells its id as written -- so an id
    # the run already had keeps its stable id -- and the other keys' endpoints
    # are remapped onto it.
    canonical_ids = {
        key: _canonical_external_id(key[0], key[1], min(group_names[key]))
        for key in groups
    }
    owners: Dict[NodeId, tuple[str, str, str]] = {}
    for key in sorted(groups, key=lambda k: (not _spells_its_id(k), k)):
        owners.setdefault(canonical_ids[key], key)

    # Iterate groups in sorted order so the output is deterministic.
    for (language, key_path, name), members in sorted(groups.items()):
        canonical_id = canonical_ids[(language, key_path, name)]
        if owners[canonical_id] != (language, key_path, name):
            id_remap.update(
                (member_id, canonical_id) for member_id in members
                if member_id != canonical_id
            )
            continue
        label = min(group_names[(language, key_path, name)])
        # ADR-0036 Ruling 2: the id kind-slot is the node's own kind
        # (external_symbol); the use-site reference syntax moves to
        # meta.reference_syntax. ``min()`` picks one deterministically; when an
        # external is reached via more than one reference syntax, only that
        # one is recorded (pinned by
        # test_boundary_ids_are_unique_even_across_reference_syntaxes).
        reference_syntax = min(group_ref_kinds[(language, key_path, name)])

        # ADR-0041 §1/§2: tier names supply-chain distance only, so
        # every boundary node is tier 3 (external), and a manifest-declared
        # direct dep is NOT promoted to tier 2. The direct/transitive/
        # undeclared declaration relationship is emitted as the `directness`
        # meta stamp instead, stamped once here (the single classification
        # chokepoint for boundary nodes).
        # The manifest owns the per-language dispatch (flat entries for
        # go/java/kotlin/python, scoped Hex/npm tables for elixir/js/ts) and
        # returns None when it cannot tell -- no stamp then (WI-juzaj).
        directness: str | None = None
        if dependency_manifest is not None:
            directness = dependency_manifest.directness_for(language, key_path)

        boundary_meta: dict[str, Any] = {"external_boundary": True}
        if directness is not None:
            boundary_meta["directness"] = directness
        # ADR-0036 Ruling 2: the use-site reference syntax lives on its
        # registered meta home, not in the id kind-slot.
        if reference_syntax != "external_symbol":
            boundary_meta["reference_syntax"] = reference_syntax

        # ADR-0041 §3: provenance class (stdlib vs third_party) of this
        # tier-3 external, from the single-source language stdlib catalog.
        # Absent when the language has no enumerated stdlib (classifier
        # returns None) — orthogonal to directness (declaration relationship).
        ecosystem: str | None = None
        if ecosystem_classifier is not None:
            ecosystem = ecosystem_classifier(language, key_path)
        # A module the project's manifest resolves to a declared or
        # locked package IS fetched from a package registry -- positive
        # evidence of ``third_party`` that needs no stdlib enumeration. Only
        # fills the gap the catalog leaves (languages with no enumerated
        # stdlib); it never relabels a catalog verdict, and it is not a
        # second stdlib recognizer (ADR-0041 §3 single-source constraint;
        # WI-juzaj).
        if ecosystem is None and directness in ("direct", "transitive"):
            ecosystem = "third_party"
        if ecosystem is not None:
            boundary_meta["ecosystem"] = ecosystem

        sym = Symbol(
            id=canonical_id,
            stable_id=_canonical_external_stable_id(language, key_path, name),
            display_label=f"{language}:{key_path}:{label}:{reference_syntax}",
            name=label,
            kind="external_symbol",
            # Registered language or None (never a path / build-tool label;
            # WI-muzuf). Raw ``language`` still feeds the id/stable_id/display_label
            # above (a separate id-slot concern).
            language=language if language in known_languages else None,
            path=NO_ANCHOR_PATH,
            span=zero_span,
            meta=boundary_meta,
            supply_chain_tier=3,
            supply_chain_reason="unresolved external reference",
            # Stamp the synthesis mechanism as origin and the
            # orchestrator-emitted AnalysisRun's execution_id as origin_run_id
            # so the node->AnalysisRun JOIN resolves (WI-sijut, WI-mosil).
            origin="boundary_external_symbol_synthesis",
            origin_run_id=origin_run_id,
        )
        boundary_nodes.append(sym)
        for member_id in members:
            # Only register the remap when canonicalization actually
            # changes the id — saves a no-op rewrite pass and lets
            # callers cheaply detect "nothing collapsed."
            if member_id != canonical_id:
                id_remap[member_id] = canonical_id

    return boundary_nodes, id_remap


def apply_external_id_remap(
    edges: List[Edge],
    id_remap: Dict[str, NodeId],
) -> List[Edge]:
    """Rewrite edges' ``src`` / ``dst`` per the remap from
    :func:`create_boundary_nodes`, dedupe collapsed edges, and capture
    per-reference attribution on collisions.

    When several dangling ids remap to one canonical boundary Symbol, their
    edges acquire the same canonical endpoint and need to dedupe against
    each other; without preserving attribution, the referring sites would
    be unanswerable from the graph alone.

    For every edge whose ``src`` is remapped, the original ``src`` id's
    path slot is captured into ``edge.meta.referring_paths`` (capped at
    :data:`_REFERRING_PATHS_CAP`). When multiple edges collapse onto the
    same ``(canonical_src, canonical_dst, edge_type)``, the
    first-encountered edge wins (matching :func:`deduplicate_edges`'s
    convention) and the colliding edges' original src paths union into
    its ``referring_paths``.

    This runs AFTER :func:`deduplicate_edges` in the pipeline, so a collapse
    here can absorb an edge that already carries ``meta["call_lines"]`` — two
    edges that were genuinely distinct at dedup time (distinct external dsts)
    become the same edge once both dsts remap to one boundary node. The
    collapse therefore unions call sites the same way it unions referring
    paths; without that, whichever edge loses takes its call sites with it.

    A C / C++ CALL FOLDS ONLY INTO ONE THAT STATED THE SAME MODULE (INV-mujov,
    ruling C4). Its external node is keyed by (language, name), so
    ``close(fd)`` under ``<unistd.h>`` and ``msg.close()`` from one caller
    reach one node; folded, one site's headers, ``call_construct`` and
    ``superseded_by`` would stand for both, by encounter order. They stay two
    edges, each with its own ``dst_ref``, and share one ``edge_key``.

    Mutates edges in place. Returns the surviving edge list (subset of
    input).
    """
    if not id_remap:
        return edges

    seen: Dict[tuple[str, Optional[str]], Edge] = {}
    out: List[Edge] = []
    for edge in edges:
        new_src = id_remap.get(edge.src, edge.src)
        new_dst = id_remap.get(edge.dst, edge.dst)
        orig_src_path: Optional[str] = None
        if new_src != edge.src:
            orig_src_path = _extract_path_slot(edge.src)
        # INV-mujov, ruling C4: a C / C++ call keeps the module it stated, read
        # before the dst loses it, so two calls from one caller that stated
        # different headers stay two edges on their one external node.
        stated = (
            target_module_slot(edge.dst, edge.dst_ref)
            if _names_call_site_homes(edge) else None
        )
        edge.src = new_src
        edge.dst = new_dst
        edge.edge_key = _compute_edge_key(new_src, new_dst, edge.edge_type)

        kept = seen.get((edge.edge_key, stated))
        if kept is None:
            if orig_src_path:
                edge.meta = dict(edge.meta or {})
                edge.meta["referring_paths"] = [orig_src_path]
            seen[(edge.edge_key, stated)] = edge
            out.append(edge)
            continue

        # Collapse case — union the call site and referring_paths into the
        # kept edge. The call-site union is unconditional: unlike
        # referring_paths it does not depend on the src having been remapped
        # (a dst-only remap collapses edges just as effectively). Routed
        # through the SAME function as ``deduplicate_edges`` so the per-site
        # rule (INV-vukiv) holds at every collapse site (this one,
        # ``deduplicate_edges`` and the producer-merge pass) —
        # this remap runs on the final graph, where a boundary-id rewrite
        # merges edges the analyzers kept apart.
        _absorb_call_site(kept, edge)
        if orig_src_path:
            kept.meta = dict(kept.meta or {})
            existing = list(kept.meta.get("referring_paths") or [])
            if orig_src_path not in existing and len(existing) < _REFERRING_PATHS_CAP:
                existing.append(orig_src_path)
            kept.meta["referring_paths"] = existing

    return out
