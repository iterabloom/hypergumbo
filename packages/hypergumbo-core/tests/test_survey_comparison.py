# SPDX-License-Identifier: AGPL-3.0-or-later
"""The survey comparison's three levels, on hand-built graphs.

Reused analysis is judged by these comparators, so what is pinned here is that
each level tells two graphs apart exactly when it
should and says HOW they differ in a form a person can act on:

* L0 (bytes): equal only when the bytes are; the first differing offset;
* L1 (graph): node and edge sets keyed by identity and the fields consumers
  read; order and timing fields ignored; missing and extra counted;
* L2 (answers): for every file as a seed, the files the reverse walk names;
  a seed whose answer differs is reported with the files missing and extra.

"Missing" always means "in the reference (the full run), not in the
candidate", which is the direction that drops a test.
"""
from __future__ import annotations

import random

from hypergumbo_core import graph_rows, survey_comparison as oracle


def _node(ident: str, path: str | None, **extra: object) -> dict[str, object]:
    return {"id": ident, "path": path, "kind": "function", "name": ident,
            "language": "python", **extra}


def _edge(src: str, dst: str, kind: str = "calls", **extra: object) -> dict[str, object]:
    return {"src": src, "dst": dst, "type": kind, "is_resolved": True,
            "meta": {"evidence_type": "ast_call_direct"}, **extra}


def _survey(nodes: list[dict[str, object]], edges: list[dict[str, object]]) -> dict[str, object]:
    return {"nodes": nodes, "edges": edges}


_BASE = _survey(
    [_node("a", "pkg/a.py"), _node("b", "pkg/b.py"), _node("t", "tests/test_a.py")],
    [_edge("a", "b"), _edge("t", "a")],
)


def test_bytes_are_equal_only_when_identical_and_the_first_difference_is_named() -> None:
    same = oracle.compare_bytes(b"abcdef", b"abcdef")
    assert same.equal and same.level == "L0"
    differ = oracle.compare_bytes(b"abcdef", b"abcXef")
    assert not differ.equal
    assert differ.detail["first_difference"] == 3
    shorter = oracle.compare_bytes(b"abc", b"abcdef")
    assert not shorter.equal and shorter.detail["first_difference"] == 3


def test_graph_level_ignores_order_and_timing_but_not_identity() -> None:
    shuffled = _survey(list(reversed(_BASE["nodes"])),  # type: ignore[arg-type]
                       [dict(e, origin_run_id="x", confidence=0.1)  # type: ignore[arg-type]
                        for e in reversed(_BASE["edges"])])  # type: ignore[arg-type]
    result = oracle.compare_graphs(shuffled, _BASE)
    assert result.equal, result.detail


def test_graph_level_counts_missing_and_extra_in_the_reference_direction() -> None:
    candidate = _survey(
        [_node("a", "pkg/a.py"), _node("b", "pkg/b.py"), _node("t", "tests/test_a.py"),
         _node("x", "pkg/x.py")],
        [_edge("a", "b")],
    )
    result = oracle.compare_graphs(candidate, _BASE)
    assert not result.equal
    assert result.detail["nodes_missing"] == 0
    assert result.detail["nodes_extra"] == 1
    assert result.detail["edges_missing"] == 1
    assert result.detail["edges_extra"] == 0
    assert ["t", "a", "calls"] == result.detail["edges_missing_sample"][0][:3]


def test_a_changed_edge_type_or_resolution_is_a_graph_difference() -> None:
    retyped = _survey(_BASE["nodes"],  # type: ignore[arg-type]
                      [_edge("a", "b", "imports"), _edge("t", "a")])
    assert not oracle.compare_graphs(retyped, _BASE).equal
    unresolved = _survey(_BASE["nodes"],  # type: ignore[arg-type]
                         [dict(_edge("a", "b"), is_resolved=False), _edge("t", "a")])
    assert not oracle.compare_graphs(unresolved, _BASE).equal


def test_answer_level_reports_the_seed_and_the_dropped_test_file() -> None:
    # The candidate lost the edge from the test to a.py: seeding b.py no longer
    # reaches the test.
    candidate = _survey(_BASE["nodes"], [_edge("a", "b")])  # type: ignore[arg-type]
    result = oracle.compare_answers(candidate, _BASE)
    assert result.level == "L2" and not result.equal
    differing = {row["seed"]: row for row in result.detail["differing_seeds"]}
    assert differing["pkg/b.py"]["missing"] == ["tests/test_a.py"]
    assert differing["pkg/b.py"]["extra"] == []
    assert result.detail["seeds_compared"] == 3


def test_answer_level_ignores_edges_that_change_no_file_answer() -> None:
    # An extra edge inside one file, and an edge of a new type between files
    # already connected, answer every file query the same way.
    candidate = _survey(
        _BASE["nodes"] + [_node("a2", "pkg/a.py")],  # type: ignore[operator]
        _BASE["edges"] + [_edge("a2", "a"), _edge("a", "b", "imports")],  # type: ignore[operator]
    )
    assert oracle.compare_answers(candidate, _BASE).equal
    assert not oracle.compare_graphs(candidate, _BASE).equal


def test_answer_level_seeds_files_of_either_graph() -> None:
    # A file only the reference has is still a seed: its answer in the
    # candidate is empty, which is a difference.
    candidate = _survey([_node("a", "pkg/a.py"), _node("t", "tests/test_a.py")],
                        [_edge("t", "a")])
    result = oracle.compare_answers(candidate, _BASE)
    seeds = {row["seed"] for row in result.detail["differing_seeds"]}
    assert "pkg/b.py" in seeds


def test_the_batched_walker_answers_as_the_single_walk_does() -> None:
    rng = random.Random(7)  # noqa: S311 -- generated graphs, not secrets
    for _round in range(40):
        paths = [f"p/f{i}.py" for i in range(rng.randint(1, 6))]
        nodes = [(f"n{i}", rng.choice(paths + [None])) for i in range(rng.randint(1, 12))]
        ids = [n for n, _p in nodes] + ["ghost"]
        edges = [(rng.choice(ids), rng.choice(ids)) for _ in range(rng.randint(0, 25))]
        reverse: dict[str, list[str]] = {}
        for src, dst in edges:
            reverse.setdefault(dst, []).append(src)
        walker = graph_rows.FileWalker(nodes, reverse)
        for seed in paths + ["f1.py", "q/none.py"]:
            assert walker.files([seed]) == graph_rows.dependent_files([seed], nodes, reverse)
        assert walker.files(paths) == graph_rows.dependent_files(paths, nodes, reverse)


def test_a_report_holds_every_level_and_says_whether_all_agree() -> None:
    report = oracle.compare_surveys(_BASE, _BASE, candidate_bytes=b"x", reference_bytes=b"x")
    assert [level.level for level in report.levels] == ["L0", "L1", "L2"]
    assert report.equal
    without_bytes = oracle.compare_surveys(_BASE, _BASE)
    assert [level.level for level in without_bytes.levels] == ["L1", "L2"]
    worse = oracle.compare_surveys(_survey(_BASE["nodes"], []), _BASE)  # type: ignore[arg-type]
    assert not worse.equal
    as_dict = worse.as_dict()
    assert as_dict["equal"] is False and {"L1", "L2"} == {lv["level"] for lv in as_dict["levels"]}


def test_the_seed_limit_compares_a_deterministic_sample() -> None:
    first = oracle.compare_answers(_BASE, _BASE, max_seeds=2)
    second = oracle.compare_answers(_BASE, _BASE, max_seeds=2)
    assert first.detail["seeds_compared"] == 2
    assert first.detail == second.detail


def test_list_and_mapping_field_values_compare_by_content() -> None:
    def with_meta(value: object) -> dict[str, object]:
        return _survey(_BASE["nodes"],  # type: ignore[arg-type]
                       [_edge("a", "b", meta={"evidence_type": value,
                                              "resolved_by": {"k": [1, 2]}})])
    assert oracle.compare_graphs(with_meta(["x", "y"]), with_meta(["x", "y"])).equal
    assert not oracle.compare_graphs(with_meta(["x", "y"]), with_meta(["y", "x"])).equal


def test_a_moved_call_line_or_another_producer_is_a_graph_difference() -> None:
    def called(**extra: object) -> dict[str, object]:
        return _survey(_BASE["nodes"], [_edge("a", "b", **extra)])  # type: ignore[arg-type]
    at_four = called(line=4, origin=["python"])
    assert oracle.compare_graphs(called(line=4, origin=["python"]), at_four).equal
    assert not oracle.compare_graphs(called(line=5, origin=["python"]), at_four).equal
    assert not oracle.compare_graphs(called(line=4, origin=["python", "scip"]), at_four).equal
    merged = {"evidence_type": "ast_call_direct", "call_lines": [4, 9]}
    assert not oracle.compare_graphs(
        called(line=4, origin=["python"], meta=merged), at_four).equal
