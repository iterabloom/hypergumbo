# SPDX-License-Identifier: AGPL-3.0-or-later
"""Graph slicing for LLM context extraction.

This module implements BFS-based graph traversal to extract relevant
subgraphs from a behavior map, suitable for providing focused context
to AI coding agents.

How It Works
------------
Given an entrypoint (function name, file path, or node ID), the slicer
performs breadth-first traversal following edges (calls, imports) to
collect related nodes. Traversal respects configurable limits:

- **max_hops**: Depth limit (default None = unlimited). When unset, max_files
  and hub_threshold bound the slice.
- **max_files**: File count limit (default 100). Keeps context focused.
- **min_confidence**: Edge confidence threshold. Filters speculative edges.
- **exclude_tests**: Skips test files to focus on production code.
- **reverse**: Direction of traversal. False = forward (what does X call?),
  True = reverse (what calls X?).
- **hub_threshold** (default 50): a node at depth 2 or more whose out-degree (forward) or in-degree (reverse) exceeds this is kept in
  the slice but not traversed through (``limits_hit`` records
  ``hub_pruned``). ``dispatches_to`` edges are exempt from the count and are
  still followed from a pruned hub.
- **pass_through_kinds** (default ``event_publisher`` / ``event_subscriber``):
  synthetic routing nodes the BFS walks through but drops from the output,
  together with every edge touching them.

Every limit that stops the walk is named in ``limits_hit`` AND sized in
``limits_detail`` (WI-mibuj): per limit, the cap value plus the nodes, edges
and files it kept out of the final slice (and, for ``hop_limit`` /
``hub_pruned``, the slice nodes it refused to expand). The flag alone could
not tell a reverse slice that lost half its callers to ``max_files`` from one
that lost none. Hub pruning and the hop limit stop a node BEFORE its edges are
filtered, so their shortfall is sized by a probe that runs the same per-edge
filters (``follow(record=False)``) without touching ``admission_stats``: an
edge another filter would refuse anyway is not a limit's shortfall. The counts
are the frontier the limit stopped -- a lower bound, since nothing beyond an
omitted node was walked (``_limits_detail``).

A forward slice adds a file's ``imports`` edges only when it reaches a
container-kind node in that file (class, module, file, ...;
``_CONTAINER_KINDS`` in ``slice_graph``): a function entry does not pull in
its file's imports (INV-tarol).

Forward vs Reverse Slicing
--------------------------
Forward slicing (reverse=False, default) answers "what does this function call?"
by following edges from caller to callee. Useful for understanding dependencies
and downstream effects. Structural edges (extends, inherits, implements,
contains) are excluded from forward BFS to prevent explosion through shared
ancestors and containment hierarchies (e.g., reaching a class via forward BFS
would otherwise fan out to ALL its member methods via "contains" edges). Two
exceptions stay traversable: the folded gRPC RPC-implementation ``implements``
edge, and the ``contains`` hop from a constructed class to its initializer
(``construction.initializer_hops``), which reverse slicing also follows.

Reverse slicing (reverse=True) answers "what calls this function?" by following
edges from callee to caller. Useful for impact analysis - understanding what
code might be affected by changes to a function.

Class-Level Slice Expansion
----------------------------
When slicing from a class/interface entry point (either forward or reverse),
the slicer automatically expands the starting set to include all member methods
(discovered via "contains" edges). For reverse slices, this finds callers of
``findById``, ``search``, etc. For forward slices, this is necessary because
"contains" edges are excluded from BFS traversal, so without expansion a class
entry would not reach its own methods.

A forward slice from a container entry also shows what the container's file
imports: the file node joins at depth 0 and is expanded through its
``imports`` edges only, each import target joining as a terminal node (the
walk still expands it if a call reaches it) that does not spend the
``max_files`` budget. Nothing else brings file imports in: not a function
entry, not a class the walk reaches, not a member that lives in another file.
The invariant is subgraph closure: every edge in a slice has both endpoints
in the slice (WI-harav).

The result is a "feature" - a subgraph with a stable ID derived from
the query parameters (sha256 of JSON-serialized query). Same query
always produces same feature ID, enabling caching and reproducibility.
``rank_slice_nodes`` then orders the slice's nodes by centrality computed on
the slice subgraph, with tier weighting and an optional test down-weight.

Why BFS (not DFS)
-----------------
BFS explores by distance from entry, so if we hit max_hops, we've seen
all nodes within N hops. DFS might go deep down one path and miss
nearby relevant code. For context extraction, "nearby" code is usually
more relevant than "deep" code.

Dataflow Slicing (ADR-0015)
----------------------------
When ``dataflow=True``, forward slicing follows only write/mutate edges as
the primary BFS chain ("what does this symbol write to, transitively?"). On
top of this, it admits **one-hop downstream reads** from writer nodes: after
visiting a node W that has at least one outgoing write/mutate edge, W's
outgoing read edges are added to the slice as terminal hops. The read-edge
destination enters ``node_ids`` and the edge enters ``edge_ids``, but the
destination is NOT enqueued for further BFS expansion. This captures "data
flows OUT: write site → downstream reads of what was written" — the
semantics ADR-0015 §6 describes — without exploding the slice into
unbounded reader chains. (See WI-saful for the option 1/2/3 tradeoff;
ADR-0038 removed the ``dest_access_mode`` annotation the option 2/3
direction relied on.)

Reverse dataflow slicing follows read edges as its primary chain and does
not apply the one-hop write rule: it is already symmetric in the opposite
direction.

Entry Matching
--------------
The entrypoint spec is matched flexibly:
1. Exact node ID match (most specific)
2. Exact file path match (all symbols in that file)
3. Path suffix match (relative paths match absolute paths ending with same suffix)
4. ``module:name`` shorthand — two identifier tokens separated by a colon
   (e.g. ``cli:main``) resolve to any symbol whose name equals the right
   side and whose file stem equals the left side. Works across any
   extension (``.py``, ``.go``, ``.ts``, ``.rb``, etc.).
5. Exact symbol name match
6. Partial name match (contains)

This lets users say `--entry login` and find `user_login`, `login_handler`, etc.
— as long as the matches share one file: name-based matches spanning more than
one file raise :class:`AmbiguousEntryError` (see :func:`raise_if_ambiguous`).
Path suffix matching enables `--entry src/main.go` to match `/home/user/repo/src/main.go`.
``module:name`` is the fastest way to disambiguate when a short name like
`main` exists in many files — e.g. `cli:main` picks the CLI entry point
directly.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import deque
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, Callable, Dict, List, Set, TypeVar

from .edge_types import (
    IMPORT_EDGE_TYPES,
    INHERITANCE_EDGE_TYPES,
    is_grpc_rpc_implementation,
)
from .construction import initializer_hops
from .ir import Symbol, Edge
from .memory_headroom import check_memory_pressure
from .member_names import MEMBER_NAME_SEPARATORS
from .paths import normalize_path, path_ends_with, is_test_node, is_utility_file
from .ranking import compute_centrality, apply_tier_weights, apply_test_weights
from .symbol_kinds import container_kind_names

# Structural edges excluded from forward slice BFS traversal.
# These cause BFS explosion through shared ancestors or containment:
# - extends/implements: forward-slicing from VoiceController would follow
#   "extends" to ApplicationController, then fan out to ALL other controllers.
# - contains: reaching a class via forward BFS would fan out to ALL member
#   methods, even siblings unrelated to the slice entry point.
# dispatches_to is NOT excluded: forward slices should traverse from
# interface methods to concrete implementations. Without this, forward
# slices dead-end at every interface call site. The hub_threshold
# parameter handles fan-out for interfaces with many implementations.
# Reverse slices still follow extends/implements (useful for "who inherits
# from this?" and "which interface does this implement?").
# When the entry point IS a container type, forward slice class expansion
# seeds the BFS with member methods so they are still reachable.
# All four live on the relationship axis (ADR-0023; WI-sahab-fatoz).
# WI-lobif: the class is-a edges come from the registry's INHERITANCE_EDGE_TYPES
# (extends/inherits/implements) rather than a hardcoded {extends, implements}
# literal that omitted `inherits`; `contains` is the file/class membership edge
# slice also treats structurally.
_STRUCTURAL_EDGE_TYPES = INHERITANCE_EDGE_TYPES | frozenset({"contains"})


class AmbiguousEntryError(Exception):
    """Raised when entry spec matches multiple symbols in different files.

    This error helps users disambiguate by showing the matching candidates
    with their file paths and node IDs.

    Attributes:
        entry_spec: The entry specification that was ambiguous.
        candidates: List of Symbol objects that matched.
    """

    def __init__(self, entry_spec: str, candidates: List[Symbol]) -> None:
        self.entry_spec = entry_spec
        self.candidates = candidates

        # Build helpful error message
        lines = [
            f"Ambiguous entry '{entry_spec}' matches {len(candidates)} symbols "
            f"in different files:",
        ]
        for sym in candidates:
            # Deserialized symbols may carry span=None (legacy maps without a
            # span key); render the line-0 convention rather than crash the
            # very error message the user needs to disambiguate.
            start = sym.span.start_line if sym.span else 0
            lines.append(f"  [{sym.language}] {sym.path}:{start}")
            lines.append(f"    ID: {sym.id}")
        lines.append("")
        # WI-kutam: only offer ``--language`` when the language axis actually
        # SPLITS this candidate set. The template appended it unconditionally,
        # so an all-python ambiguity told the user to run ``--language python``
        # and get the identical error back. Reported twice from dogfooding, on
        # two candidate shapes: a real symbol against a
        # ``python:external:0-0:...:unresolved`` synthetic, and a same-name
        # collision across two packages (``cli:main``).
        #
        # NOTHING IS SUBSTITUTED FOR IT, and that is deliberate. ``--entry``
        # accepts "symbol name, file path, node ID" and every candidate's ID is
        # printed above, so the full-ID remedy is the applicable one and it was
        # always there. The tempting additions are not: ``--path`` is the REPO
        # ROOT rather than a file filter, and there is no ``--file`` flag — so
        # suggesting either would reproduce this exact defect one flag over.
        if len({sym.language for sym in candidates}) > 1:
            lines.append(
                "Use a full node ID to disambiguate, or filter with --language.",
            )
        else:
            lines.append("Use a full node ID (shown above) to disambiguate.")

        super().__init__("\n".join(lines))


_Candidate = TypeVar("_Candidate")


def _symbol_kind(sym: Any) -> str:
    return str(sym.kind)


def prefer_definitions(
    candidates: List[_Candidate], kind: Callable[[_Candidate], str] = _symbol_kind,
) -> List[_Candidate]:
    """Drop ``external_symbol`` placeholders when a real node also matched.

    A name the repository defines AND calls unresolved from elsewhere (a Rust
    ``#[no_mangle]`` function a C++ wrapper calls through a generated header)
    matches twice: the definition and the boundary placeholder
    ``cpp:external:0-0:<name>:external_symbol``, whose path is ``<external>``.
    The placeholder is no second definition, so it must not make the name
    ambiguous. Two real definitions in two files are still ambiguous
    (:func:`raise_if_ambiguous`), and a name that matches only placeholders
    keeps them, so an external call target can still be looked up. Shared by
    ``slice --entry`` (:func:`slice_graph`) and ``explain``. ``kind`` reads a
    candidate's kind, so ``explain`` filters the map's dicts as they are:
    converting every match of a broad name to a Symbol cost about 1.4 KB and
    8 us a match.
    """
    real = [sym for sym in candidates if kind(sym) != "external_symbol"]
    return real if real else candidates


def raise_if_ambiguous(entry_spec: str, candidates: List[Symbol]) -> None:
    """Enforce the shared ambiguity policy for a resolved entry spec (INV-nogof).

    A name-based ``entry_spec`` that resolves to symbols spanning more than one
    file is ambiguous: the caller must disambiguate. An exact node-ID match is
    never ambiguous (a full ID names one identity), and same-file duplicates are
    not ambiguous (they are distinct definitions in a single location the caller
    already pinned). Raises :class:`AmbiguousEntryError` in the ambiguous case,
    returns ``None`` otherwise.

    This was previously an inline block inside :func:`slice_graph`; ``explain``
    silently picked *every* match instead, so identical input produced an error
    from ``slice`` but an unbounded dump from ``explain``. Extracting the policy
    to one function lets both read subcommands enforce it identically.
    """
    if len(candidates) <= 1:
        return
    # An exact ID match names a single identity — never ambiguous.
    if any(sym.id == entry_spec for sym in candidates):
        return
    # Multiple matches in one file are distinct definitions, not ambiguity.
    if len({sym.path for sym in candidates}) > 1:
        raise AmbiguousEntryError(entry_spec, candidates)


@dataclass
class SliceQuery:
    """Configuration for a graph slice operation.

    Attributes:
        entrypoint: Symbol name, file path, or node ID to start from.
        max_hops: Maximum traversal depth. None (default) means unlimited —
                  max_files and hub_threshold bound the slice instead.
        max_files: Maximum number of files to include (default: 100).
        min_confidence: Minimum edge confidence to follow (default: 0.0).
        exclude_tests: Whether to exclude test files (default: False).
        exclude_utility: Whether to exclude utility files (docs, examples, scripts).
        method: Traversal method, currently only "bfs" supported.
        reverse: If True, find callers of the entry point (backward traversal).
                 If False (default), find callees (forward traversal).
        max_tier: Maximum supply chain tier to include (1-4). None means no
                  tier filtering. Lower tiers are higher priority.
        language: Filter entry point matches to this language (e.g., "python").
        hub_threshold: Maximum out-degree (forward) or in-degree (reverse) a
                       node may have before it is pruned: included in the slice
                       but NOT traversed through. Default 50 prunes only the
                       top ~1% of nodes by degree. None disables pruning.
        exclude_imports: If True, exclude import edges from both traversal and
                        output. This produces a call-graph-only slice, removing
                        file-level package dependencies that can constitute 60%+
                        of edges in large codebases. Default False.
        pass_through_kinds: Node kinds to traverse through during BFS but
                           exclude from the output node_ids. These are typically
                           synthetic routing nodes (event_publisher, event_subscriber)
                           that connect real code through IPC channels. The BFS
                           still follows their edges, but the final slice only
                           contains real code nodes. Edges touching filtered nodes
                           are also excluded. Default: {event_publisher, event_subscriber}.
        dataflow: If True, only follow edges where a write/mutate at the source
                  connects to a read at the destination (ADR-0015). Produces
                  tighter slices of actual data dependencies. Edges without
                  access_mode metadata are still followed (to avoid breaking
                  slices when annotation is incomplete). Default False.
    """

    entrypoint: str
    max_hops: int | None = None
    max_files: int = 100
    min_confidence: float = 0.0
    exclude_tests: bool = False
    exclude_utility: bool = False
    method: str = "bfs"
    reverse: bool = False
    max_tier: int | None = None
    language: str | None = None
    hub_threshold: int | None = 50
    exclude_imports: bool = False
    pass_through_kinds: frozenset[str] = frozenset({
        "event_publisher", "event_subscriber",
    })
    dataflow: bool = False

    def to_dict(self) -> dict:
        """Serialize query to dict for feature output."""
        result = {
            "method": self.method,
            "entrypoint": self.entrypoint,
            "hops": self.max_hops,
            "max_files": self.max_files,
            "exclude_tests": self.exclude_tests,
            "exclude_utility": self.exclude_utility,
            "reverse": self.reverse,
        }
        if self.min_confidence:
            # INV-rakot: echo the confidence threshold so the slice is
            # reproducible from its JSON. Omitted at the 0.0 default (no
            # filtering, so it did not influence the slice) — consistent with
            # the other conditional echoes and stable for the feature_id hash.
            result["min_confidence"] = self.min_confidence
        if self.max_tier is not None:
            result["max_tier"] = self.max_tier
        if self.language is not None:
            result["language"] = self.language
        if self.hub_threshold is not None:
            result["hub_threshold"] = self.hub_threshold
        if self.exclude_imports:
            result["exclude_imports"] = True
        if self.pass_through_kinds:
            result["pass_through_kinds"] = sorted(self.pass_through_kinds)
        if self.dataflow:
            result["dataflow"] = True
        return result


@dataclass
class SliceResult:
    """Result of a graph slice operation.

    Attributes:
        entry_nodes: IDs of the entry point nodes.
        node_ids: IDs of all nodes in the slice.
        edge_ids: IDs of all edges in the slice.
        query: The query that produced this result.
        limits_hit: List of limits that were reached (e.g., "hop_limit").
        limits_detail: The shortfall magnitude of each limit in
            ``limits_hit`` (WI-mibuj), keyed by the same names; empty when no
            limit was hit. See :func:`_limits_detail` for the counters.
        admission_stats: Per-rule edge-admission counters for forward dataflow
            BFS (WI-hukoh Phase A telemetry). Empty dict unless the query has
            ``dataflow=True``. Keys:
            ``admitted_writer_src`` (edge admitted because access_mode in
            {write, mutate}), ``admitted_downstream_read`` (WI-saful option 1
            terminal admission from writer node), ``admitted_no_annotation``
            (edge had no access_mode — graceful-degrade admission),
            ``admitted_reverse_read`` (reverse-mode read-edge admission),
            ``rejected_read_from_non_writer`` (source is a reader outside any
            writer chain — the case option 3 would catch),
            ``rejected_other`` (rejected for another mode reason, e.g. delete).
    """

    entry_nodes: List[str]
    node_ids: Set[str]
    edge_ids: Set[str]
    query: SliceQuery
    limits_hit: List[str] = field(default_factory=list)
    limits_detail: Dict[str, Dict[str, int]] = field(default_factory=dict)
    node_depths: Dict[str, int] = field(default_factory=dict)
    node_tiers: Dict[str, int] = field(default_factory=dict)
    admission_stats: Dict[str, int] = field(default_factory=dict)

    @property
    def feature_id(self) -> str:
        """Compute stable feature ID from query spec."""
        query_json = json.dumps(self.query.to_dict(), sort_keys=True)
        hash_hex = hashlib.sha256(query_json.encode()).hexdigest()
        return f"sha256:{hash_hex}"

    def to_dict(self) -> dict:
        """Serialize to spec-compliant feature structure."""
        result = {
            "id": self.feature_id,
            "name": self.query.entrypoint,
            "entry_nodes": self.entry_nodes,
            "node_ids": sorted(self.node_ids),
            "edge_ids": sorted(self.edge_ids),
            "query": self.query.to_dict(),
            "limits_hit": self.limits_hit,
        }
        if self.limits_detail:
            result["limits_detail"] = {
                limit: dict(sorted(counts.items()))
                for limit, counts in sorted(self.limits_detail.items())
            }
        if self.node_depths:
            result["node_depths"] = dict(sorted(self.node_depths.items()))
        if self.node_tiers:
            result["node_tiers"] = dict(sorted(self.node_tiers.items()))
        if self.admission_stats:
            result["admission_stats"] = dict(sorted(self.admission_stats.items()))
        return result


def qualified_name_ends_with(qualified_name: str | None, spec: str) -> bool:
    """Whether ``spec`` is ``qualified_name`` or its end from a separator
    (``MEMBER_NAME_SEPARATORS``) on: ``stock::Shelf::Put`` for
    ``shop::stock::Shelf::Put``, not ``tock::Shelf::Put``."""
    if not qualified_name or not qualified_name.endswith(spec):
        return False
    before = qualified_name[: len(qualified_name) - len(spec)]
    return not before or before.endswith(MEMBER_NAME_SEPARATORS)


def find_named_nodes(
    nodes: List[Symbol], entry_spec: str, language: str | None = None, *, paths: bool = True,
) -> List[Symbol]:
    """The nodes ``entry_spec`` names in full, by the first rule that finds any:

    1. Exact match on node ID
    2. Exact match on file path
    3. Path suffix match (relative path matches absolute path ending with suffix)
    4. ``module:name`` shorthand — file stem + symbol name (WI-hogun)
    5. Exact match on symbol name
    6. The qualified name, or the end of it from a separator on
       (:func:`qualified_name_ends_with`)

    A word that is only part of a name finds nothing here, so a caller that
    answers for one symbol can refuse it; :func:`find_entry_nodes` accepts it.

    Args:
        nodes: All available nodes.
        entry_spec: The name, path or ID.
        language: Optional language filter (e.g., "python").
        paths: Whether a file's path names its nodes (rules 2 and 3).

    Returns:
        List of matching nodes, empty when nothing has that name.
    """
    # Apply language filter if specified
    if language:
        nodes = [n for n in nodes if n.language == language]

    # Try exact ID match first
    exact_id_matches = [n for n in nodes if n.id == entry_spec]
    if exact_id_matches:
        return exact_id_matches

    # Try exact file path match
    exact_path_matches = [n for n in nodes if paths and n.path == entry_spec]
    if exact_path_matches:
        return exact_path_matches

    # Try path suffix match (handles relative paths like "src/main.go")
    # Only if entry_spec looks like a path (contains / or \)
    if paths and ("/" in entry_spec or "\\" in entry_spec):
        normalized_spec = normalize_path(entry_spec)
        suffix_matches = [
            n for n in nodes
            if path_ends_with(n.path, normalized_spec)
        ]
        if suffix_matches:
            return suffix_matches

    # Try module:name shorthand (WI-hogun). Pattern: <ident>:<ident> —
    # resolve to any symbol whose name equals the right side AND whose
    # file's basename (sans extension) equals the left side. Lets callers
    # say `cli:main` instead of hunting for `packages/hg/src/hg/cli.py`.
    # Identifier parts only — a slash on either side falls through.
    shorthand = _MODULE_NAME_SHORTHAND.match(entry_spec)
    if shorthand is not None:
        module, name = shorthand.group(1), shorthand.group(2)
        module_name_matches = [
            n for n in nodes
            if n.name == name and _file_basename_matches(n.path, module)
        ]
        if module_name_matches:
            return module_name_matches

    # Try exact name match
    exact_name_matches = [n for n in nodes if n.name == entry_spec]
    if exact_name_matches:
        return exact_name_matches

    return [
        n for n in nodes if qualified_name_ends_with(n.qualified_name, entry_spec)
    ]


def find_entry_nodes(
    nodes: List[Symbol], entry_spec: str, language: str | None = None
) -> List[Symbol]:
    """Find nodes matching the entry specification.

    The nodes it names in full (:func:`find_named_nodes`, whose rules are tried
    in order), or, when there are none, every node whose name contains it.

    Args:
        nodes: All available nodes.
        entry_spec: Entry point specification (name, path, or ID).
        language: Optional language filter (e.g., "python").

    Returns:
        List of matching nodes.
    """
    return find_named_nodes(nodes, entry_spec, language) or [
        n for n in nodes
        if entry_spec in n.name and (not language or n.language == language)
    ]


_MODULE_NAME_SHORTHAND = re.compile(
    r"^([a-zA-Z_][a-zA-Z0-9_]*):([a-zA-Z_][a-zA-Z0-9_]*)$"
)


def _file_basename_matches(path: str, module: str) -> bool:
    """True when `path`'s file stem (basename sans extension) equals `module`.

    Used by the ``module:name`` entry-spec shorthand (WI-hogun). Works on
    both absolute and relative paths and handles any extension so
    ``cli:main`` resolves across ``cli.py``, ``cli.go``, ``cli.ts``, etc.
    """
    if not path:
        return False
    return PurePosixPath(path).stem == module


def slice_graph(
    nodes: List[Symbol],
    edges: List[Edge],
    query: SliceQuery,
) -> SliceResult:
    """Perform BFS graph traversal from entry points.

    For forward slicing (reverse=False), follows edges from caller to callee
    to answer "what does X call?"

    For reverse slicing (reverse=True), follows edges from callee to caller
    to answer "what calls X?"

    Args:
        nodes: All nodes in the graph.
        edges: All edges in the graph.
        query: Slice configuration.

    Returns:
        SliceResult containing the subgraph.

    It starts with the memory guard (``memory_headroom``): a slice is a
    phase of its own, and a ``MemoryPressureError`` stops the command.
    """
    check_memory_pressure(phase="slice")
    # Build lookup structures
    node_by_id: Dict[str, Symbol] = {n.id: n for n in nodes}
    ctor_hops = set(initializer_hops(nodes, edges))

    # Build edge maps for both directions
    edges_from: Dict[str, List[Edge]] = {}  # src -> edges (for forward traversal)
    edges_to: Dict[str, List[Edge]] = {}    # dst -> edges (for reverse traversal)
    for edge in edges:
        if edge.src not in edges_from:
            edges_from[edge.src] = []
        edges_from[edge.src].append(edge)

        if edge.dst not in edges_to:
            edges_to[edge.dst] = []
        edges_to[edge.dst].append(edge)

    # ADR-0015 §6 / WI-saful option (1): precompute "writer" nodes for the
    # one-hop downstream read admission rule. A node is a writer if it has at
    # least one outgoing write/mutate edge. In forward dataflow mode, after a
    # writer is visited by BFS, its outgoing read edges are admitted as
    # one-hop terminals: the edge and the destination node enter the slice
    # but the destination is NOT enqueued (so reader chains don't explode).
    # This implements "data flows OUT (write site → downstream reads of what
    # was written)" from the source's access_mode alone (ADR-0038 removed the
    # dest_access_mode annotation the old option-2/option-3 direction relied on).
    writer_node_ids: Set[str] = set()
    if query.dataflow and not query.reverse:
        for edge in edges:
            if edge.meta is not None and "access_mode" in edge.meta:
                if edge.meta["access_mode"] in ("write", "mutate"):
                    writer_node_ids.add(edge.src)

    # WI-hukoh Phase A: per-rule admission counters for dataflow BFS. Empty
    # unless dataflow mode is active. See SliceResult.admission_stats docstring
    # for key semantics. These counts are incremented at the dataflow decision
    # point only — downstream filters (confidence, tier, hub threshold, file
    # limit) may still reject edges that were admitted here, so the admission
    # totals are an upper bound on what actually lands in the slice.
    admission_stats: Dict[str, int] = {}
    if query.dataflow:
        admission_stats = {
            "admitted_writer_src": 0,
            "admitted_downstream_read": 0,
            "admitted_no_annotation": 0,
            "admitted_reverse_read": 0,
            "rejected_read_from_non_writer": 0,
            "rejected_other": 0,
        }

    # Build file path -> file node IDs mapping for import edge lookup
    # Import edges source from file nodes with ID format: {lang}:{path}:1-1:file:file
    # We collect all unique (path, language) combinations from nodes
    file_node_ids: Dict[str, List[str]] = {}
    for node in nodes:
        if node.path not in file_node_ids:
            file_node_ids[node.path] = []
        # Construct the file node ID that import edges use as source
        file_id = f"{node.language}:{node.path}:1-1:file:file"
        if file_id not in file_node_ids[node.path]:
            file_node_ids[node.path].append(file_id)

    # Find entry nodes; a placeholder yields to a real definition of the name.
    entry_nodes = prefer_definitions(
        find_entry_nodes(nodes, query.entrypoint, query.language)
    )
    if not entry_nodes:
        return SliceResult(
            entry_nodes=[],
            node_ids=set(),
            edge_ids=set(),
            query=query,
            limits_hit=[],
        )

    # Check for ambiguous entry: multiple name-based matches in different files
    # (shared policy — INV-nogof; explain enforces the same via raise_if_ambiguous).
    raise_if_ambiguous(query.entrypoint, entry_nodes)

    # Track results
    visited_nodes: Set[str] = set()
    visited_edges: Set[str] = set()
    files_seen: Set[str] = set()
    limits_hit: List[str] = []
    entry_node_ids: Set[str] = {n.id for n in entry_nodes}
    node_depths: Dict[str, int] = {}
    node_tiers: Dict[str, int] = {}
    # WI-harav: file nodes admitted for their ``imports`` edges only (the
    # file of a container ENTRY). The BFS expands them through imports
    # edges alone and treats every import target as terminal.
    imports_only: Set[str] = set()
    # Nodes so far in the slice only as such an import target.
    import_terminals: Set[str] = set()

    def seed_file_imports(file_path: str) -> None:
        """Admit the file node(s) of ``file_path`` so their imports enter.

        The file node joins the slice at depth 0 (it is the entry
        container's own scope) and is queued; the BFS then follows its
        ``imports`` edges through the same filters as every other edge, so
        each import edge enters together with both its endpoints. A file
        id with no node behind it is skipped: its edges could not close.
        """
        for file_node_id in file_node_ids.get(file_path, []):
            file_node = node_by_id.get(file_node_id)
            if file_node is None or file_node_id in visited_nodes:
                continue
            visited_nodes.add(file_node_id)
            imports_only.add(file_node_id)
            node_depths[file_node_id] = 0
            node_tiers[file_node_id] = getattr(file_node, 'supply_chain_tier', 1)
            queue.append((file_node_id, 0))

    # BFS state: (node_id, current_hop)
    queue: deque[tuple[str, int]] = deque()

    # Container kinds that should be expanded to member methods for reverse slicing.
    # When reverse-slicing from a class/interface, we also want to find callers of
    # its methods, not just edges pointing directly to the class node.
    #
    # WI-totam: the SAME set the containment linker roots members under
    # (``symbol_kinds.container_kind_names``), so every kind that owns members
    # expands to them. A hand-written copy here lacked ``object``
    # (Kotlin/Scala), ``contract``, ``record``, ``union``, go ``type`` and
    # pony's ``actor``, and a slice entering one returned only itself.
    _CONTAINER_KINDS = container_kind_names()

    # Paths of container entries whose file imports join the slice.
    import_scopes: List[str] = []

    # Initialize with entry nodes
    for entry in entry_nodes:
        if query.exclude_tests and is_test_node(entry.path, entry.meta):
            continue
        if query.exclude_utility and is_utility_file(entry.path):
            continue
        queue.append((entry.id, 0))
        visited_nodes.add(entry.id)
        node_depths[entry.id] = 0
        node_tiers[entry.id] = getattr(entry, 'supply_chain_tier', 1)
        files_seen.add(entry.path)
        # The file's imports belong to a forward slice (unless imports are
        # excluded) -- INV-tarol: ONLY when the entry is a container/file
        # kind. A function-entry slice must not absorb its containing file's
        # imports: those edges (src=file-node) are not reachable from the
        # function and pollute the slice with above-scope content.
        if (not query.reverse and not query.exclude_imports
                and entry.kind in _CONTAINER_KINDS):
            import_scopes.append(entry.path)

    # Class expansion: when entry nodes include container types (class,
    # interface, etc.), auto-expand to include member methods as additional
    # starting points. For reverse slices, this finds callers of member
    # methods (e.g., --reverse --entry OwnerRepository finds callers of
    # findById, search, etc.). For forward slices, this is needed because
    # 'contains' edges are excluded from forward BFS traversal, so without
    # expansion the class entry would not reach its own methods.
    for entry in entry_nodes:
        if entry.kind not in _CONTAINER_KINDS:
            continue
        # Follow 'contains' edges FROM this class to find member methods
        for edge in edges_from.get(entry.id, []):
            if edge.edge_type != "contains":
                continue
            member = node_by_id.get(edge.dst)
            if member is None:  # pragma: no cover - edge dst always in node_by_id
                continue
            if query.exclude_tests and is_test_node(member.path, member.meta):
                continue
            if query.exclude_utility and is_utility_file(member.path):
                continue
            if member.id not in visited_nodes:
                visited_nodes.add(member.id)
                node_depths[member.id] = 0
                node_tiers[member.id] = getattr(member, 'supply_chain_tier', 1)
                files_seen.add(member.path)
                queue.append((member.id, 0))
                # WI-harav: a member in another file (a Go method beside
                # its type) does not bring that file's imports: the file is
                # not the entry's scope, and its node is not in the slice.

    # WI-harav: the entry containers' file nodes join after every entry is
    # in, so an entry that IS a file node keeps its full expansion.
    for scope_path in import_scopes:
        seed_file_imports(scope_path)

    # WI-mibuj: what each limit STOPPED, so a truncated slice can say how
    # much is missing instead of only that something is. limit -> ids of
    # the edges it refused (with the edge itself, for the pass-through
    # check) and of the nodes it kept out; hop_limit / hub_pruned also
    # record the slice nodes they refused to expand.
    limit_edges: Dict[str, Dict[str, Edge]] = {}
    limit_nodes: Dict[str, Set[str]] = {}
    not_expanded: Dict[str, Set[str]] = {}

    def hit(limit: str) -> None:
        if limit not in limits_hit:
            limits_hit.append(limit)

    def record_stopped(limit: str, edge: Edge, next_node: Symbol) -> None:
        limit_edges.setdefault(limit, {})[edge.id] = edge
        limit_nodes.setdefault(limit, set()).add(next_node.id)

    def follow(
        edge: Edge, current_id: str, record: bool,
    ) -> tuple[Symbol, bool] | None:
        """Apply every per-edge filter except the file limit.

        Returns ``(next_node, terminal)`` when ``edge`` may be followed, else
        ``None``. ``record=False`` is the PROBE used to size what hub pruning
        and the hop limit stopped (WI-mibuj): it applies the same filters but
        leaves ``admission_stats`` and ``limits_hit`` untouched, so an edge a
        filter would refuse anyway is never counted as a limit's shortfall.
        """
        # Filter by confidence
        if edge.confidence < query.min_confidence:
            return None

        # Skip structural edges to prevent BFS explosion:
        # - Forward: structural edges (extends, implements, contains)
        #   are excluded to prevent fan-out through shared ancestors
        #   (e.g., all controllers sharing ApplicationController).
        #   Note: dispatches_to is NOT structural — it IS followed.
        # - Reverse: 'contains' edges are excluded to prevent false positives.
        #   Without this, reverse slice from method M would traverse
        #   M → Class (via contains) → unrelated callers of Class.
        #   extends/implements are kept in reverse (useful for "who
        #   inherits from this?" queries).
        # The folded gRPC RPC-implementation edge (``implements`` +
        # meta['protocol']='grpc', audit-findings 0016) is kept forward-
        # traversable — it is a cross-service reachability conduit
        # (client → stub → server → impl), not a plain structural
        # 'implements' — so it is NOT forward-skipped here.
        # WI-satal: the one ``contains`` edge that IS a call -- a
        # constructed class to its initializer (``construction.py``).
        # py / js_ts / dart land a construction on the CLASS, so without
        # this a forward slice stopped at the class and a reverse slice
        # from ``__init__`` found no caller.
        is_ctor_hop = (edge.src, edge.dst) in ctor_hops
        if (
            not query.reverse
            and edge.edge_type in _STRUCTURAL_EDGE_TYPES
            and not is_grpc_rpc_implementation(edge.edge_type, edge.meta)
            and not is_ctor_hop
        ):
            return None
        if query.reverse and edge.edge_type == "contains" and not is_ctor_hop:
            return None

        # Skip import edges when exclude_imports is set.
        # Import edges are file-level package dependencies, not
        # function-level call relationships.
        if query.exclude_imports and edge.edge_type in IMPORT_EDGE_TYPES:
            return None

        # ADR-0015: dataflow mode — only follow data-dependency chains.
        # Forward: follow write/mutate edges (find what this symbol writes to).
        #   PLUS one-hop downstream read admission from writer nodes
        #   (WI-saful option 1): when current_id is a writer (has any
        #   outgoing write/mutate edge), its outgoing read edges are
        #   admitted as terminals — the dst is added to the slice but
        #   NOT enqueued for further BFS expansion.
        # Reverse: follow read edges (find who reads from this symbol).
        # Edges without access_mode metadata are still followed (graceful
        # degradation when annotation coverage is incomplete).
        #
        # WI-hukoh: every branch increments a counter in admission_stats
        # so per-rule admission frequency can be measured on real repos.
        # A probe (record=False) counts nothing: the counters describe the
        # walk, not the sizing of what a limit stopped.
        terminal = False
        stat = None
        admitted = True
        if query.dataflow and edge.meta is not None and "access_mode" in edge.meta:
            mode = edge.meta["access_mode"]
            if query.reverse:
                admitted = mode == "read"
                stat = "admitted_reverse_read" if admitted else "rejected_other"
            elif mode in ("write", "mutate"):
                stat = "admitted_writer_src"
            elif mode == "read" and current_id in writer_node_ids:
                stat = "admitted_downstream_read"
                terminal = True
            else:
                # Rejected by the dataflow rule. (The old
                # would_admit_dst_reader predictive counter read
                # dest_access_mode, removed in ADR-0038 ruling 3.)
                admitted = False
                stat = (
                    "rejected_read_from_non_writer" if mode == "read"
                    else "rejected_other"
                )
        elif query.dataflow:
            # No access_mode on the edge: graceful degradation admits it.
            stat = "admitted_no_annotation"
        if record and stat is not None:
            admission_stats[stat] += 1
        if not admitted:
            return None

        # Get the node at the other end of the edge: reverse follows edges
        # TO current, so next is src; forward follows edges FROM it, so dst.
        next_node = node_by_id.get(edge.src if query.reverse else edge.dst)
        if next_node is None:
            return None

        # Filter test nodes (by path or annotation, e.g. Rust #[test])
        if query.exclude_tests and is_test_node(next_node.path, next_node.meta):
            return None

        # Filter utility files (docs, examples, scripts)
        if query.exclude_utility and is_utility_file(next_node.path):
            return None

        # Check tier limit
        if query.max_tier is not None:
            node_tier = getattr(next_node, 'supply_chain_tier', 1)
            if node_tier > query.max_tier:
                if record:
                    hit("tier_limit")
                    record_stopped("tier_limit", edge, next_node)
                return None

        return next_node, terminal

    def probe_stopped(limit: str, current_id: str, stopped: List[Edge]) -> None:
        """Record the edges a limit kept ``current_id`` from expanding."""
        not_expanded.setdefault(limit, set()).add(current_id)
        for edge in stopped:
            followed = follow(edge, current_id, record=False)
            if followed is not None:
                record_stopped(limit, edge, followed[0])

    # BFS traversal
    while queue:
        current_id, hop = queue.popleft()

        # Get edges to follow based on direction
        if query.reverse:
            # Reverse: follow edges TO this node (find callers)
            relevant_edges = edges_to.get(current_id, [])
        else:
            # Forward: follow edges FROM this node (find callees)
            relevant_edges = edges_from.get(current_id, [])
            if current_id in imports_only:
                relevant_edges = [
                    e for e in relevant_edges if e.edge_type == "imports"
                ]

        # Check hop limit for next level (None means unlimited)
        if query.max_hops is not None and hop >= query.max_hops:
            hit("hop_limit")
            probe_stopped("hop_limit", current_id, relevant_edges)
            continue

        # Hub node pruning: skip traversal for high-degree nodes.
        # Entry nodes and their immediate neighbors (depth ≤ 1) are exempt.
        # This prevents the common "main → run()" pattern from producing
        # nearly-empty slices when run() is a large orchestrator function.
        # dispatches_to edges are exempt from the count: they represent
        # intentional architectural fan-out (registry dispatch), not noisy
        # utility calls. Without this exemption, dispatch sites like
        # run_all_analyzers (100+ handlers) get hub-pruned and the slice
        # misses all registered handlers.
        if (
            query.hub_threshold is not None
            and current_id not in entry_node_ids
            and hop >= 2
        ):
            non_dispatch_edges = [
                e for e in relevant_edges
                if e.edge_type != "dispatches_to"
            ]
            if len(non_dispatch_edges) > query.hub_threshold:
                hit("hub_pruned")
                probe_stopped("hub_pruned", current_id, non_dispatch_edges)
                # Still follow dispatches_to edges even when hub-pruned
                relevant_edges = [
                    e for e in relevant_edges
                    if e.edge_type == "dispatches_to"
                ]
                if not relevant_edges:
                    continue

        for edge in relevant_edges:
            followed = follow(edge, current_id, record=True)
            if followed is None:
                continue
            next_node, terminal = followed

            # Check file limit. Import targets of an entry container's file
            # are exempt: they are terminal, and a file of thirty imports
            # must not spend the budget the call walk needs.
            if current_id in imports_only:
                pass
            elif next_node.path not in files_seen:
                if len(files_seen) >= query.max_files:
                    hit("file_limit")
                    record_stopped("file_limit", edge, next_node)
                    continue
                files_seen.add(next_node.path)

            # Visit edge and node
            visited_edges.add(edge.id)

            if next_node.id not in visited_nodes:
                visited_nodes.add(next_node.id)
                node_depths[next_node.id] = hop + 1
                node_tiers[next_node.id] = getattr(
                    next_node, 'supply_chain_tier', 1,
                )
                # Terminal edges (one-hop downstream reads from writers)
                # admit the destination but do NOT enqueue it for further
                # BFS expansion. See WI-saful option (1).
                # An import target of an entry container's file is
                # terminal too: the slice shows what the scope imports, not
                # what the imported modules do. A class REACHED by the walk
                # brings no file imports (WI-harav): its file node is not in
                # the slice, so those edges would have an endpoint outside.
                if current_id in imports_only:
                    import_terminals.add(next_node.id)
                elif not terminal:
                    queue.append((next_node.id, hop + 1))
            elif (next_node.id in import_terminals and not terminal
                    and current_id not in imports_only):
                # The walk itself reaches a node it first met as an import
                # target: it is expanded like any node the walk reaches.
                import_terminals.discard(next_node.id)
                queue.append((next_node.id, hop + 1))

    # Filter pass-through synthetic nodes: they were traversed during BFS
    # but should not appear in the output (they represent IPC channels,
    # not real code).  Edges touching filtered nodes are also removed.
    if query.pass_through_kinds:
        pass_through_ids = {
            nid for nid in visited_nodes
            if node_by_id.get(nid) is not None
            and node_by_id[nid].kind in query.pass_through_kinds
        }
        if pass_through_ids:
            visited_nodes -= pass_through_ids
            # Build edge lookup for fast membership check
            edge_by_id = {e.id: e for e in edges}
            visited_edges = {
                eid for eid in visited_edges
                if eid in edge_by_id
                and edge_by_id[eid].src not in pass_through_ids
                and edge_by_id[eid].dst not in pass_through_ids
            }
            for nid in pass_through_ids:
                node_depths.pop(nid, None)
                node_tiers.pop(nid, None)

    return SliceResult(
        entry_nodes=[n.id for n in entry_nodes],
        node_ids=visited_nodes,
        edge_ids=visited_edges,
        query=query,
        limits_hit=limits_hit,
        limits_detail=_limits_detail(
            query, limits_hit, limit_edges, limit_nodes, not_expanded,
            visited_nodes, visited_edges, node_by_id,
        ),
        node_depths=node_depths,
        node_tiers=node_tiers,
        admission_stats=admission_stats,
    )


def _limits_detail(
    query: SliceQuery,
    limits_hit: List[str],
    limit_edges: Dict[str, Dict[str, Edge]],
    limit_nodes: Dict[str, Set[str]],
    not_expanded: Dict[str, Set[str]],
    slice_nodes: Set[str],
    slice_edges: Set[str],
    node_by_id: Dict[str, Symbol],
) -> Dict[str, Dict[str, int]]:
    """Size what each limit in ``limits_hit`` kept out of the slice (WI-mibuj).

    Per limit, against the FINAL slice (after pass-through filtering):

    - ``cap``: the query value that bounded the walk (``max_files``,
      ``hub_threshold``, ``max_hops`` or ``max_tier``).
    - ``nodes_omitted``: distinct nodes at the far end of an edge that passed
      every other filter, were refused by this limit, and are NOT in the
      slice -- a node the limit stopped once but the walk reached another way
      is not omitted.
    - ``edges_omitted``: distinct such edges absent from the slice. An edge
      can be omitted while its far-end node is present (a pruned hub's edge
      to a node reached elsewhere).
    - ``files_omitted``: distinct files of the omitted nodes that hold no
      slice node.
    - ``nodes_not_expanded`` (``hop_limit`` / ``hub_pruned`` only): slice
      nodes whose expansion the limit refused.

    Pass-through nodes, and edges touching one, never appear in the output,
    so they are never counted as omitted.

    The counts are the FRONTIER the limit stopped, not the total: what lies
    beyond an omitted node was never walked, so the true shortfall is at
    least ``nodes_omitted`` and may be larger. The same node can be counted
    under two limits, so the per-limit counts do not sum to a union.
    """
    caps: Dict[str, int | None] = {
        "file_limit": query.max_files,
        "hub_pruned": query.hub_threshold,
        "hop_limit": query.max_hops,
        "tier_limit": query.max_tier,
    }

    # Every id here was resolved through node_by_id when it was recorded or
    # admitted, so the lookups cannot miss.
    def outputs(node_id: str) -> bool:
        return node_by_id[node_id].kind not in query.pass_through_kinds

    slice_files = {node_by_id[nid].path for nid in slice_nodes}
    detail: Dict[str, Dict[str, int]] = {}
    for limit in limits_hit:
        # A limit is only ever hit when its cap is set.
        cap = caps[limit]
        assert cap is not None
        nodes = {
            nid for nid in limit_nodes.get(limit, set()) - slice_nodes
            if outputs(nid)
        }
        edges = [
            e for eid, e in limit_edges.get(limit, {}).items()
            if eid not in slice_edges and outputs(e.src) and outputs(e.dst)
        ]
        counts = {
            "cap": cap,
            "nodes_omitted": len(nodes),
            "edges_omitted": len(edges),
            "files_omitted": len({node_by_id[nid].path for nid in nodes} - slice_files),
        }
        if limit in ("hop_limit", "hub_pruned"):
            counts["nodes_not_expanded"] = len(not_expanded.get(limit, set()))
        detail[limit] = counts
    return detail


def rank_slice_nodes(
    result: SliceResult,
    nodes: List[Symbol],
    edges: List[Edge],
    first_party_priority: bool = True,
    test_weight: float | None = None,
) -> List[str]:
    """Rank nodes in a slice by importance.

    Uses centrality and tier weighting to order the slice nodes from
    most to least important. This enables more informative output for
    LLMs and users.

    Args:
        result: The slice result containing node_ids to rank.
        nodes: All nodes in the graph (for looking up symbols).
        edges: All edges in the graph (for computing centrality).
        first_party_priority: If True, boost first-party code ranking.
        test_weight: If set, multiply test file node centrality by this value.
            Useful for reverse slicing where production callers should rank
            higher than test callers. Default None (no test weighting).

    Returns:
        List of node IDs ordered by importance (highest first).
    """
    # Filter to only nodes in the slice
    node_by_id: Dict[str, Symbol] = {n.id: n for n in nodes}
    slice_nodes = [node_by_id[nid] for nid in result.node_ids if nid in node_by_id]

    if not slice_nodes:
        return sorted(result.node_ids)

    # Filter edges to only those within the slice
    slice_node_ids = result.node_ids
    slice_edges = [
        e for e in edges
        if e.src in slice_node_ids and e.dst in slice_node_ids
    ]

    # Compute centrality on the subgraph
    centrality = compute_centrality(slice_nodes, slice_edges)

    # Apply tier weighting if enabled
    if first_party_priority:
        weighted = apply_tier_weights(centrality, slice_nodes)
    else:
        weighted = centrality

    # Apply test file weighting if specified
    if test_weight is not None:
        weighted = apply_test_weights(weighted, slice_nodes, test_weight)

    # Sort by weighted centrality (highest first), then by name for stability
    sorted_nodes = sorted(
        slice_nodes,
        key=lambda s: (-weighted.get(s.id, 0), s.name)
    )

    return [n.id for n in sorted_nodes]
