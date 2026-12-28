# SPDX-License-Identifier: AGPL-3.0-or-later
"""Metrics computation for behavior map output.

Computes summary statistics from nodes and edges:
- Total counts (nodes, edges, files)
- Average confidence across edges, plus the distribution behind it
  (``edge_confidence``: histogram + median)
- Per-language breakdowns
- Per-supply-chain-tier breakdowns
- ``call_resolution``: per caller language, what the map knows of each
  call's callee (:func:`call_resolution`)
- A ``debug`` sub-block with introspection counts
  (``unique_paths_in_analysis``, ``analyzed_file_symbols``, and an
  optional ``profile_files_sum`` when a ``profile`` is supplied)

These metrics help agents quickly assess the scope and quality
of an analysis without traversing the full graph. The supply chain
tier breakdown shows how many nodes/edges come from first-party code
vs external dependencies.

Why ``edge_confidence`` exists (WI-zimor): edge confidence is not a
continuous quantity. Producers stamp per-evidence-type literals (ADR-0039
ruling 1; WI-famiv), so a real map is a handful of tight spikes -- on this
repository's self map 0.85 / 0.4 / 0.5 / 0.95 / 0.9 / 0.8 carry 99.8% of
edges -- and the scalar ``avg_confidence`` (0.746 there) lands BETWEEN
spikes, on a value no edge carries. Thresholding on it cuts between spikes.
The histogram shows the shape; the median is the LOWER median
(as ``statistics.median_low``), so it is always a value some edge carries
(an even-count midpoint could again sit between two spikes). Histogram
keys are the value at 0.01 resolution (``f"{c:.2f}"``), ascending: the
literal producers use two decimals, so their spikes are exact, while the
few producers that multiply confidences (e.g. ``0.85 * lookup * penalty``)
fold into their 0.01 bucket, which bounds the key set to 101 on [0, 1].
Mode and multimodality are derivable from the histogram and are not
published separately. Both summaries are over EDGES only: nodes carry no
``confidence`` (``Symbol`` has none). With no confidence-bearing edge the
median is ``None`` and the histogram empty -- no measurement, said
positively -- while ``avg_confidence`` keeps its legacy ``0.0``
placeholder, which the empty histogram lets a reader recognise.

A projected view has its own block (``view_metrics``, WI-lokuj). A compact
or tiered view holds a selection of the map's nodes in a slimmed form, and
its ``metrics`` used to be ``compute_metrics`` over those slim records. The
slim form has no ``supply_chain`` block, so every node fell into tier
``unknown``; the selections hold no ``kind == "file"`` node, so every
language read ``files: 0``; and the whole repository's framework-pattern
counts sat unlabelled beside counts of a one-node selection. Two of those
print a value the view cannot know as a measured one. So a view's block is
computed from the selected nodes' FULL records, leaves out every figure a
selection cannot support, and keeps the figures about the repository under
one key that says so:

- ``total_nodes``, ``total_edges``, ``total_files``, ``avg_confidence``,
  ``edge_confidence``, ``languages.<lang>.{nodes, edges}`` and
  ``by_supply_chain_tier`` describe the view's own arrays;
- ``repository.framework_patterns`` is the source map's, unchanged;
- ``languages.<lang>.files`` and ``debug`` are absent: the first counts file
  nodes, which a selection does not hold, and ``debug`` restates
  ``total_files``, that same count and a sum over ``profile``, which the
  view carries itself;
- ``call_resolution`` is absent: it is a figure about every call a language
  makes, and a view holds a selection of them, in a form that may not say
  whether a call was resolved.
"""
from __future__ import annotations

from typing import Any, Dict, List


#: The module slot of an unresolved edge that says nothing about where its
#: target lives (ADR-0037; ``analyze.edge_target.UNKNOWN_MODULE``).
_NO_MODULE = "external"


def call_resolution(
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
    answered_stubs: List[Dict[str, Any]] | None = None,
) -> Dict[str, Dict[str, int]]:
    """Per caller language, what the map knows of each call's callee.

    ONE COUNT PER EDGE of the call family (``axis_meta_keys.call_family_edge_types``),
    under the language of the node the call is made from. An edge is one
    (caller, callee) pair, however many lines the caller makes the call on, so
    these are not counts of call sites.

    * ``in_repository``: the callee is a symbol of the map (``is_resolved``).
    * ``module_named``: unresolved, and the edge names the module the callee
      lives in (a library, the standard library, a module left out of the
      analysis). The callee is outside the map, and known.
    * ``module_candidates``, for a C or C++ callee, in place of
      ``module_named``: there the module slot lists the headers the calling
      file can see (``ir.module_slot_lists_call_site_homes``), so the callee is
      in one of several named places.
    * ``unknown``: unresolved, and nothing says where the callee lives.
    * ``answered_stubs``: the stubs another edge answered, which the survey
      keeps in ``superseded_stubs`` (ADR-0057 section 14.2). They are in none
      of the counts above and not in ``edges``: each is a second record of a
      call ``in_repository`` already counts.
    * ``edges``: the sum of the first three (or four) for the language.
    * ``in_dependency_files`` and ``unknown_in_dependency_files``, listed
      only for a language that makes a call from such a file: how many of
      ``edges``, and of ``unknown``, are made in a file that is a dependency
      kept in the tree (supply-chain tier 3: ``vendor/``, ``node_modules/``).
      They are counted in ``edges`` and ``unknown`` like any other call; a
      type backend that indexes only the project's own packages (scip-go)
      answers none of them, so a tree that vendors its dependencies can have
      most of its unknown calls there (dnscrypt-proxy: 4,024 of 4,038).

    WHY THIS IS IN THE MAP. "How many calls could not be resolved" is asked of
    every run with a type backend, and a count made outside the tool has to
    repeat these distinctions by hand. One made in 2026-12 took answered stubs
    for open calls and reported Python at 24.6% unknown where the map said
    about 5 to 14%.

    A language is listed when it makes at least one call-family edge or has an
    answered stub. An edge whose caller is not a node is counted under
    ``unknown`` language, as ``languages`` does.
    """
    from .axis_meta_keys import call_family_edge_types
    from .ir import module_slot_lists_call_site_homes, target_module_slot

    from .supply_chain import Tier

    family = call_family_edge_types()
    language_of: Dict[str, str] = {
        node.get("id", ""): node.get("language") or node.get("discovery_language") or "unknown"
        for node in nodes
    }
    in_a_dependency = {
        node.get("id", "") for node in nodes
        if (node.get("supply_chain") or {}).get("tier") == Tier.EXTERNAL_DEP
    }
    out: Dict[str, Dict[str, int]] = {}

    def row(edge: Dict[str, Any]) -> Dict[str, int]:
        language = language_of.get(edge.get("src", ""), "unknown")
        return out.setdefault(language, {
            "edges": 0, "in_repository": 0, "unknown": 0, "answered_stubs": 0,
        })

    for edge in edges:
        edge_type = edge.get("type")
        if edge_type not in family:
            continue
        counts = row(edge)
        counts["edges"] += 1
        vendored = edge.get("src", "") in in_a_dependency
        if vendored:
            counts["in_dependency_files"] = counts.get("in_dependency_files", 0) + 1
            counts.setdefault("unknown_in_dependency_files", 0)
        if edge.get("is_resolved"):
            counts["in_repository"] += 1
            continue
        dst = edge.get("dst", "")
        if target_module_slot(dst, edge.get("dst_ref")) == _NO_MODULE:
            counts["unknown"] += 1
            if vendored:
                counts["unknown_in_dependency_files"] += 1
        elif module_slot_lists_call_site_homes(edge_type, dst):
            counts["module_candidates"] = counts.get("module_candidates", 0) + 1
        else:
            counts["module_named"] = counts.get("module_named", 0) + 1
    for stub in answered_stubs or ():
        if stub.get("type") in family:
            row(stub)["answered_stubs"] += 1
    return {language: out[language] for language in sorted(out)}


def _edge_confidence_distribution(confidences: List[float]) -> Dict[str, Any]:
    """Histogram (0.01 resolution, ascending keys) + lower median.

    ``median`` is ``None`` when there is nothing to summarise, so an empty
    input is not reported as a measured confidence of 0.
    """
    ordered = sorted(confidences)
    histogram: Dict[str, int] = {}
    for value in ordered:
        key = f"{value:.2f}"
        histogram[key] = histogram.get(key, 0) + 1
    # Lower median (== statistics.median_low): the middle value for an odd
    # count, the lower of the two middle values for an even one -- always a
    # value some edge carries.
    median = round(ordered[(len(ordered) - 1) // 2], 3) if ordered else None
    return {"histogram": histogram, "median": median}


def compute_metrics(
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
    profile: Dict[str, Any] | None = None,
    framework_patterns: Dict[str, int] | None = None,
    answered_stubs: List[Dict[str, Any]] | None = None,
) -> Dict[str, Any]:
    """Compute metrics from nodes and edges.

    Args:
        nodes: List of node dicts (must have 'language', 'path' fields).
        edges: List of edge dicts (must have 'confidence', 'src' fields).
        profile: Optional repo profile dict (the ``behavior_map["profile"]``
            block). When supplied, the profile-language-sum file count
            rides in ``debug.profile_files_sum`` (introspection only).
        framework_patterns: Framework-pattern enrichment's per-YAML counts
            (``framework_patterns.enrich_symbols(report=...)``, WI-tivif),
            carried as ``framework_patterns``; ``{}`` when not supplied.
        answered_stubs: The survey's ``superseded_stubs["edges"]``, counted
            in ``call_resolution`` and nowhere else.

    Returns:
        Metrics dict with total_nodes, total_edges, avg_confidence,
        edge_confidence (``{histogram, median}`` over edge confidence --
        see the module docstring), total_files, per-language breakdowns,
        and a ``debug`` sub-block with introspection counts.

        ``total_files`` is the **node-distinct-path** count — the number
        of distinct ``node.path`` values that survive analysis. INV-mozaf
        canonical definition: the count consumers see when they group
        ``nodes`` by ``path`` is the same number that appears in
        ``metrics.total_files``. The profile-language sum (legacy
        WI-soraj value) over-counts because the profile counts files on
        disk before analyzer filtering / ``find_files`` size caps /
        skipped passes; it now rides in ``debug.profile_files_sum`` for
        diagnostic use only. The ``analyzed_file_symbols`` count
        (``kind == "file"`` Symbol entities) remains in ``debug`` for
        introspection — it counts file-as-Symbol nodes, not distinct paths.
    """
    total_nodes = len(nodes)
    total_edges = len(edges)

    # Edge confidence: mean (legacy scalar) plus the distribution behind it
    # (WI-zimor; see module docstring). Edges only -- nodes carry none.
    confidences = [e.get("confidence", 0.0) for e in edges if "confidence" in e]
    avg_confidence = sum(confidences) / len(confidences) if confidences else 0.0
    edge_confidence = _edge_confidence_distribution(confidences)

    # INV-mozaf canonical definition (WI-soraj re-canonicalization):
    # ``total_files`` = unique path count across nodes. Matches what
    # consumers see when they group ``nodes`` by path. The profile-
    # language sum (legacy "files on disk" semantics) over-counts vs the
    # node-distinct path count by the number of files an analyzer
    # discovered but couldn't fully analyze (e.g., over the size cap, or
    # syntax-error fail) and now rides in ``debug.profile_files_sum``
    # for introspection.
    # INV-mozaf: the ``<external>`` sentinel path on external_symbol boundary
    # nodes is a placeholder, not a real file — exclude it so total_files
    # counts only path-bearing source files (the invariant is "total_files ==
    # number of files that contributed at least one node"). Without this, the
    # single ``<external>`` bucket inflates the count by 1 on any repo with
    # external references.
    unique_paths = len({
        n.get("path")
        for n in nodes
        if n.get("path") and n.get("path") != "<external>"
    })
    file_kind_count = sum(1 for n in nodes if n.get("kind") == "file")
    total_files = unique_paths
    profile_files_sum: int | None = None
    if profile is not None:
        profile_languages = profile.get("languages") or {}
        profile_files_sum = sum(
            (stats or {}).get("files", 0) for stats in profile_languages.values()
        )

    # Group by language
    languages: Dict[str, Dict[str, int]] = {}
    node_id_to_lang: Dict[str, str] = {}

    for node in nodes:
        # ADR-0031: Class B synthetic stand-ins (linker-emitted protocol
        # symbols) carry language=None and discovery_language=<host>. For
        # per-language metric aggregation, attribute them to their host
        # discovery language so cross-language metrics stay meaningful.
        # node.get("language", "unknown") returns None when the key is
        # present with value None, not the default — so handle explicitly.
        lang = node.get("language") or node.get("discovery_language") or "unknown"
        node_id = node.get("id", "")
        node_id_to_lang[node_id] = lang

        if lang not in languages:
            languages[lang] = {"nodes": 0, "edges": 0, "files": 0}
        languages[lang]["nodes"] += 1
        # WI-ninaj: per-language file rollup — count file-kind nodes per
        # language so ``metrics.languages.<lang>.files`` reads the real count
        # instead of an always-0 placeholder. Node-derived (file-kind node
        # count), consistent with ``total_files`` being the distinct node-path
        # count rather than the over-counting profile-language sum.
        if node.get("kind") == "file":
            languages[lang]["files"] += 1

    # Count edges per language (based on source node's language)
    for edge in edges:
        src_id = edge.get("src", "")
        lang = node_id_to_lang.get(src_id, "unknown")
        if lang not in languages:
            languages[lang] = {"nodes": 0, "edges": 0, "files": 0}
        languages[lang]["edges"] += 1

    # Group by supply chain tier. Populated by iterating the ANALYZED node
    # set below, so it enumerates only tiers that carry >=1 analyzed node —
    # in practice the analyzed tiers 1-3 (first_party / internal_dep /
    # external_dep). Tier 4 (derived) is excluded from analysis (spec §14),
    # emits no nodes, and therefore never gets a bucket here; it surfaces
    # solely as ``supply_chain_summary.derived_skipped``. The resulting
    # tier-set disagreement between the two summary surfaces is intentional,
    # not an omission (WI-nibul): an always-empty ``derived`` bucket here
    # would be a structurally-always-0 field, which ADR-0040 forbids.
    by_supply_chain_tier: Dict[str, Dict[str, int]] = {}
    node_id_to_tier: Dict[str, str] = {}

    for node in nodes:
        supply_chain = node.get("supply_chain", {})
        tier_name = supply_chain.get("tier_name", "unknown")
        node_id = node.get("id", "")
        node_id_to_tier[node_id] = tier_name

        if tier_name not in by_supply_chain_tier:
            by_supply_chain_tier[tier_name] = {
                "nodes": 0, "edges": 0, "edges_incident": 0,
            }
        by_supply_chain_tier[tier_name]["nodes"] += 1

    # Count edges per supply chain tier. Two views (WI-modom):
    # - ``edges``: counted once by the SOURCE node's tier. Each edge counts once,
    #   so the per-tier ``edges`` sum reconciles to the resolved-src edge total.
    #   Third-party tier 3 is a graph SINK (dependencies are referenced, not
    #   sources), so its ``edges`` legitimately reads ~0 (INV-higop: tier 2 is
    #   internal / project-side per ADR-0041 — a source that CAN have out-edges,
    #   not lumped with tier 3 as an external-dependency sink).
    # - ``edges_incident``: counts an edge once per DISTINCT resolved endpoint
    #   tier (either-endpoint), so a tier's actual graph contribution is visible
    #   (a tier-3 dependency referenced by N edges shows N incident, not 0). This
    #   view double-counts cross-tier edges by design and does NOT sum to the
    #   total (the src-tier ``edges`` view is the reconciling one).
    # INV-jukok: an unresolved endpoint (not in node_id_to_tier) is skipped
    # rather than minting an "unknown" bucket — tier counts reference real nodes.
    for edge in edges:
        src_tier = node_id_to_tier.get(edge.get("src", ""))
        dst_tier = node_id_to_tier.get(edge.get("dst", ""))
        if src_tier is not None:
            by_supply_chain_tier[src_tier]["edges"] += 1
        for incident_tier in {src_tier, dst_tier}:
            if incident_tier is not None:
                by_supply_chain_tier[incident_tier]["edges_incident"] += 1

    debug: Dict[str, Any] = {
        "unique_paths_in_analysis": unique_paths,
        "analyzed_file_symbols": file_kind_count,
    }
    if profile_files_sum is not None:
        debug["profile_files_sum"] = profile_files_sum
    return {
        "total_nodes": total_nodes,
        "total_edges": total_edges,
        "total_files": total_files,
        "avg_confidence": round(avg_confidence, 3),
        "edge_confidence": edge_confidence,
        "languages": languages,
        "call_resolution": call_resolution(nodes, edges, answered_stubs),
        "by_supply_chain_tier": by_supply_chain_tier,
        "framework_patterns": dict(sorted((framework_patterns or {}).items())),
        "debug": debug,
    }


def view_metrics(
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
    source_metrics: Dict[str, Any],
) -> Dict[str, Any]:
    """Metrics of a projected view (compact or tiered); see the module docstring.

    Args:
        nodes: The selected nodes' FULL dicts (``Symbol.to_dict()``), not the
            slim records the view writes: the per-tier breakdown reads
            ``supply_chain``, which the slim form drops.
        edges: The view's edges, full or slim (``src``, ``dst`` and
            ``confidence`` are read).
        source_metrics: The ``metrics`` block of the map the view was
            projected from. Its ``framework_patterns`` is carried under
            ``repository``; a source without the key gives a view without
            ``repository``, since an absent count is not a count of nothing.

    The function reads the source block and never the view's own, so
    computing a view's metrics twice gives the same block.
    """
    metrics = compute_metrics(nodes, edges)
    # The block counts the view's own arrays under the names the survey uses
    # for the whole repository (``languages``, ``total_nodes``), so it says
    # which it counts (WI-kojof); the survey's block has no ``scope`` and
    # counts the repository.
    metrics["scope"] = "view"
    del metrics["debug"]
    del metrics["framework_patterns"]
    # A selection's edges may be slim (no ``type``, ``is_resolved`` or
    # ``dst_ref``) and are a part of each caller's calls: a per-language
    # figure about "what is known of a callee" cannot be read off them.
    del metrics["call_resolution"]
    for counts in metrics["languages"].values():
        del counts["files"]
    if "framework_patterns" in source_metrics:
        metrics["repository"] = {
            "framework_patterns": source_metrics["framework_patterns"],
        }
    return metrics
