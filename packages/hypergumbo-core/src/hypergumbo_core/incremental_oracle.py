# SPDX-License-Identifier: AGPL-3.0-or-later
"""Telling two analysis graphs apart: the incremental-equals-full oracle.

WHAT PROBLEM THIS SOLVES. Any reuse of earlier analysis (a stored graph
patched for the files that changed, a per-file cache, a cached linker
extraction) is only as good as the proof that its output equals a fresh full
run. A reuse bug is silent: the output looks complete and is stale. So the
comparison is built first, apart from every reuse mechanism, and every later
step is judged by it (ADR draft ``docs/adr/0068-incremental-analysis.md``).

THREE LEVELS, because consumers need different strengths of agreement and a
candidate can meet a weak level while failing a strong one (the December
field report's prototype matched every file query on 12 real changes but the
full edge set on only 3 of them):

* **L0, bytes.** Two ``survey --reproducible`` files, byte for byte. Needed by
  anything that stands in for the survey file itself (the results cache, a
  committed survey, a digest).
* **L1, graph.** The node set and the edge set, keyed by identity plus the
  fields consumers branch on (:data:`NODE_FIELDS`, :data:`EDGE_FIELDS`), with
  order, timing, run ids and scores ignored. Needed by anything that reads
  edges: slice, taint, centrality, a structural diff.
* **L2, answers.** For every file as a seed, the files the reverse walk of
  :mod:`graph_rows` names. Needed by smart-test's selection, the CI manifest
  spot-check and navigation hints. Two graphs that differ in L1 may agree here
  (an edge inside one file, an edge whose endpoints were already connected).

DIRECTION. Every comparison takes a CANDIDATE (the thing under test) and a
REFERENCE (a full run). "Missing" is in the reference and not the candidate:
the direction that drops a test. "Extra" is the other way: the direction that
runs a test too many.

NO I/O. The caller reads the files and hands in loaded surveys (and their
bytes, when L0 is wanted). ``scripts/incremental-oracle`` is that caller.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional, Sequence

from .graph_rows import FileWalker

#: Node fields the graph level compares, besides the id.
NODE_FIELDS = ("kind", "name", "path", "language", "stable_id", "qualified_name")
#: Edge fields the graph level compares (``meta`` keys spelled ``meta.<key>``).
EDGE_FIELDS = ("src", "dst", "type", "is_resolved", "meta.evidence_type", "meta.resolved_by")
#: How many differing records each report lists by name.
SAMPLE = 10


@dataclass(frozen=True)
class LevelResult:
    """One level's verdict: whether the two graphs agree, and how they differ."""

    level: str
    equal: bool
    detail: Mapping[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        """The verdict as JSON-ready data."""
        return {"level": self.level, "equal": self.equal, **dict(self.detail)}


@dataclass(frozen=True)
class Report:
    """Every level compared, strictest first."""

    levels: tuple[LevelResult, ...]

    @property
    def equal(self) -> bool:
        """Whether every level compared agrees."""
        return all(level.equal for level in self.levels)

    def as_dict(self) -> dict[str, Any]:
        """The report as JSON-ready data."""
        return {"equal": self.equal, "levels": [level.as_dict() for level in self.levels]}


def compare_bytes(candidate: bytes, reference: bytes) -> LevelResult:
    """L0: equal only when the bytes are; otherwise the first differing offset."""
    if candidate == reference:
        return LevelResult("L0", True, {"bytes": len(reference)})
    first = next((i for i, (a, b) in enumerate(zip(candidate, reference, strict=False)) if a != b),
                 min(len(candidate), len(reference)))
    return LevelResult("L0", False, {
        "first_difference": first, "candidate_bytes": len(candidate),
        "reference_bytes": len(reference)})


def _field(record: Mapping[str, Any], name: str) -> Any:
    if name.startswith("meta."):
        meta = record.get("meta") or {}
        return meta.get(name[5:]) if isinstance(meta, Mapping) else None
    return record.get(name)


def _frozen(value: Any) -> Any:
    """A hashable stand-in for a JSON value."""
    if isinstance(value, list):
        return tuple(_frozen(item) for item in value)
    if isinstance(value, dict):
        return tuple(sorted((key, _frozen(item)) for key, item in value.items()))
    return value


def node_keys(survey: Mapping[str, Any]) -> set[tuple[Any, ...]]:
    """The graph level's view of a survey's nodes: id plus :data:`NODE_FIELDS`."""
    return {(node.get("id"), *(_frozen(_field(node, name)) for name in NODE_FIELDS))
            for node in survey.get("nodes", ())}


def edge_keys(survey: Mapping[str, Any]) -> set[tuple[Any, ...]]:
    """The graph level's view of a survey's edges: :data:`EDGE_FIELDS`."""
    return {tuple(_frozen(_field(edge, name)) for name in EDGE_FIELDS)
            for edge in survey.get("edges", ())}


def _sample(items: Iterable[tuple[Any, ...]]) -> list[list[Any]]:
    return [list(item) for item in sorted(items, key=repr)[:SAMPLE]]


def compare_graphs(candidate: Mapping[str, Any], reference: Mapping[str, Any]) -> LevelResult:
    """L1: the node and edge sets, as :func:`node_keys` and :func:`edge_keys`
    see them."""
    cand_nodes, ref_nodes = node_keys(candidate), node_keys(reference)
    cand_edges, ref_edges = edge_keys(candidate), edge_keys(reference)
    nodes_missing, nodes_extra = ref_nodes - cand_nodes, cand_nodes - ref_nodes
    edges_missing, edges_extra = ref_edges - cand_edges, cand_edges - ref_edges
    equal = not (nodes_missing or nodes_extra or edges_missing or edges_extra)
    return LevelResult("L1", equal, {
        "reference_nodes": len(ref_nodes), "reference_edges": len(ref_edges),
        "nodes_missing": len(nodes_missing), "nodes_extra": len(nodes_extra),
        "edges_missing": len(edges_missing), "edges_extra": len(edges_extra),
        "nodes_missing_sample": _sample(nodes_missing),
        "nodes_extra_sample": _sample(nodes_extra),
        "edges_missing_sample": _sample(edges_missing),
        "edges_extra_sample": _sample(edges_extra),
    })


def walker_of(survey: Mapping[str, Any]) -> FileWalker[str]:
    """A :class:`graph_rows.FileWalker` over a loaded survey's nodes and edges."""
    nodes = [(str(node["id"]), node.get("path") or None) for node in survey.get("nodes", ())]
    reverse: dict[str, list[str]] = {}
    for edge in survey.get("edges", ()):
        reverse.setdefault(str(edge["dst"]), []).append(str(edge["src"]))
    return FileWalker(nodes, reverse)


def files_of(survey: Mapping[str, Any]) -> set[str]:
    """Every file a node of the survey is in."""
    return {str(node["path"]) for node in survey.get("nodes", ()) if node.get("path")}


def compare_answers(
    candidate: Mapping[str, Any],
    reference: Mapping[str, Any],
    *,
    seeds: Optional[Sequence[str]] = None,
    max_seeds: Optional[int] = None,
) -> LevelResult:
    """L2: for every seed file, the files the reverse walk names.

    ``seeds`` defaults to every file either graph has a node in. ``max_seeds``
    compares a sample of them instead, drawn with a fixed seed so two calls
    on the same graphs compare the same files.
    """
    chosen = sorted(seeds if seeds is not None else files_of(candidate) | files_of(reference))
    if max_seeds is not None and len(chosen) > max_seeds:
        chosen = sorted(random.Random(0).sample(chosen, max_seeds))  # noqa: S311 -- a sample, not a secret
    cand_walk, ref_walk = walker_of(candidate), walker_of(reference)
    differing: list[dict[str, Any]] = []
    for seed in chosen:
        got, want = set(cand_walk.files([seed])), set(ref_walk.files([seed]))
        if got != want:
            differing.append({"seed": seed, "missing": sorted(want - got),
                              "extra": sorted(got - want)})
    return LevelResult("L2", not differing, {
        "seeds_compared": len(chosen),
        "seeds_differing": len(differing),
        "seeds_missing_files": sum(1 for row in differing if row["missing"]),
        "differing_seeds": differing,
    })


def compare_surveys(
    candidate: Mapping[str, Any],
    reference: Mapping[str, Any],
    *,
    candidate_bytes: Optional[bytes] = None,
    reference_bytes: Optional[bytes] = None,
    max_seeds: Optional[int] = None,
) -> Report:
    """Every level: L0 when both byte strings are given, then L1 and L2."""
    levels: list[LevelResult] = []
    if candidate_bytes is not None and reference_bytes is not None:
        levels.append(compare_bytes(candidate_bytes, reference_bytes))
    levels.append(compare_graphs(candidate, reference))
    levels.append(compare_answers(candidate, reference, max_seeds=max_seeds))
    return Report(tuple(levels))
