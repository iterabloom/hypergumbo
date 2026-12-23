# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo_core.split_suggest`` and ``hypergumbo split-suggest`` (ADR-0068).

The behavior maps are written by hand, so each expected part, link and
cycle follows from the fixture. Most assertions are properties (every unit
placed once, cut links counted, a cycle named, the same answer whatever the
input order) rather than golden output, as AGENTS.md asks.
"""
from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import main
from hypergumbo_core.split_suggest import cycles, graph, louvain, partition, report, units
from hypergumbo_core.split_suggest.graph import Link

F = "pkg/big.py"


def node(name: str, start: int, end: int, kind: str = "function", path: str = F,
         lang: str = "python", **extra: Any) -> dict[str, Any]:
    return {"id": f"{lang}:{path}:{start}-{end}:{name}:{kind}", "name": name, "kind": kind,
            "path": path, "language": lang, "span": {"start_line": start, "end_line": end},
            **extra}


def edge(src: dict[str, Any], dst: dict[str, Any], etype: str = "calls", line: int = 1,
         resolved: bool = True) -> dict[str, Any]:
    return {"src": src["id"], "dst": dst["id"], "type": etype, "line": line,
            "is_resolved": resolved}


def clique(prefix: str, start: int, n: int = 3, size: int = 100) -> tuple[list[dict], list[dict]]:
    """``n`` functions of ``size`` lines from ``start``, each calling every other."""
    ns = [node(f"{prefix}{i}", start + i * size, start + i * size + size - 1) for i in range(n)]
    es = [edge(a, b) for a in ns for b in ns if a is not b]
    return ns, es


def two_features() -> tuple[list[dict], list[dict]]:
    a, ea = clique("a", 1)
    b, eb = clique("b", 1001)
    return a + b, ea + eb + [edge(a[0], b[0], line=5)]


def build(nodes: list[dict], edges: list[dict], min_part_lines: int = 200) -> dict[str, Any]:
    return report.build({"nodes": nodes, "edges": edges}, F, min_part_lines=min_part_lines)


def placed_once(payload: dict[str, Any]) -> None:
    ids = [u["id"] for p in payload["parts"] for u in p["units"]]
    assert len(ids) == len(set(ids)) == payload["summary"]["units"]


# ---------------------------------------------------------------- units


def test_units_roll_members_up_and_skip_containers() -> None:
    nodes = [
        node("big", 1, 300, kind="file"),
        node("Widget", 10, 60, kind="class"),
        node("Widget.run", 20, 30, kind="method"),
        node("helper", 70, 90),
        node("LIMIT", 5, 5, kind="variable"),
        {"id": "x", "path": F, "kind": "function"},  # no span
        node("other", 1, 9, path="pkg/other.py"),
    ]
    fu = units.file_units(nodes, F)
    assert [u.name for u in fu.units] == ["LIMIT", "Widget", "helper"]
    assert fu.unit_of[nodes[2]["id"]] == nodes[1]["id"]
    assert fu.no_span == 1
    assert fu.language == "python"
    assert fu.opened_types == []


def test_a_dominant_type_is_opened_into_its_members() -> None:
    cls = node("Big", 1, 1000, kind="class", lang="java", path="Big.java")
    m1 = node("Big.a", 10, 400, kind="method", lang="java", path="Big.java")
    m2 = node("Big.b", 410, 990, kind="method", lang="java", path="Big.java")
    inner = node("Big.a.x", 20, 30, kind="function", lang="java", path="Big.java")
    fu = units.file_units([cls, m1, m2, inner], "Big.java")
    assert fu.opened_types == ["Big"]
    by_name = {u.name: u for u in fu.units}
    assert set(by_name) == {"Big", "Big.a", "Big.b"}
    assert by_name["Big"].opened and by_name["Big"].lines == 1000 - 391 - 581
    assert fu.unit_of[inner["id"]] == m1["id"]
    assert by_name["Big.a"].as_dict()["opened_type"] is False


def test_a_dominant_type_with_one_child_stays_whole() -> None:
    cls = node("Big", 1, 100, kind="class")
    only = node("Big.a", 2, 99, kind="method")
    fu = units.file_units([cls, only], F)
    assert [u.name for u in fu.units] == ["Big"] and fu.opened_types == []


def test_bad_spans_and_missing_ids_are_skipped() -> None:
    bad = node("bad", 10, 5)
    zero = {"id": "z", "path": F, "kind": "function", "span": {"start_line": 0, "end_line": 3}}
    no_id = {"path": F, "kind": "function", "span": {"start_line": 1, "end_line": 3}}
    fu = units.file_units([bad, zero, no_id], F)
    assert fu.units == [] and fu.no_span == 2


# ---------------------------------------------------------------- graph


def test_links_bind_at_load_or_call_and_skip_unresolved_and_contains() -> None:
    f = node("f", 1, 10)
    v = node("V", 12, 12, kind="variable")
    c = node("C", 20, 40, kind="class")
    d = node("deco", 50, 60)
    outside = node("user", 1, 5, path="pkg/user.py")
    test = node("test_f", 1, 5, path="tests/test_big.py")
    callee = node("lib", 1, 5, path="pkg/lib.py")
    edges = [
        edge(f, v, "references"),
        edge(v, f),  # a variable's initialiser calls f: load
        edge(c, d, "decorated_by"),
        edge(f, c, "contains"),
        edge(f, d, resolved=False),
        edge(outside, f),
        {"src": "pkg/user.py:file", "dst": f["id"], "type": "imports", "is_resolved": True},
        edge(test, f),
        edge(f, callee),
        edge(f, {"id": "ghost"}),
        {"src": f["id"], "dst": c["id"], "type": "calls", "line": "x"},
    ]
    nodes = [f, v, c, d, outside, test, callee,
             {"id": "pkg/user.py:file", "path": "pkg/user.py", "kind": "file"}]
    fu = units.file_units(nodes, F)
    fg = graph.build(nodes, edges, fu)
    got = {(lk.src_unit, lk.dst_unit, lk.binds_at) for lk in fg.links}
    assert got == {(f["id"], v["id"], "call"), (v["id"], f["id"], "load"),
                   (c["id"], d["id"], "load"), (f["id"], c["id"], "call")}
    assert next(lk for lk in fg.links if lk.dst_unit == c["id"]).line is None
    assert fg.weights[graph.pair(f["id"], v["id"])] == 2.0
    assert fg.fingerprints[f["id"]] == frozenset({"u:pkg/user.py", "c:pkg/lib.py"})
    assert fg.outside_users[f["id"]] == 1


def test_pair_and_jaccard() -> None:
    assert graph.pair("b", "a") == ("a", "b") == graph.pair("a", "b")
    assert graph.jaccard(frozenset(), frozenset()) == 0.0
    assert graph.jaccard(frozenset({"x", "y"}), frozenset({"y"})) == 0.5


# ---------------------------------------------------------------- louvain


def _clique_weights(names: list[str]) -> dict[tuple[str, str], float]:
    return {graph.pair(a, b): 1.0 for a in names for b in names if a < b}


def test_louvain_finds_two_cliques_and_is_order_independent() -> None:
    w = _clique_weights(["a1", "a2", "a3", "a4"])
    w.update(_clique_weights(["b1", "b2", "b3", "b4"]))
    w[("a1", "b1")] = 1.0
    nodes = sorted({n for pair in w for n in pair})
    first = louvain.partition(nodes, w)
    assert len(set(first.values())) == 2
    assert first["a1"] == first["a4"] != first["b1"] == first["b4"]
    rng = random.Random(7)  # noqa: S311 - a reproducible shuffle, not a secret
    for _ in range(5):
        items = list(w.items())
        rng.shuffle(items)
        shuffled = nodes[:]
        rng.shuffle(shuffled)
        assert louvain.partition(shuffled, dict(items)) == first
    assert louvain.modularity(w, first) > 0.3


def test_louvain_edge_cases() -> None:
    assert louvain.partition([], {}) == {}
    assert louvain.partition(["a", "b"], {}) == {"a": 0, "b": 1}
    assert louvain.partition(["a", "b"], {("a", "z"): 1.0, ("a", "b"): 0.0}) == {"a": 0, "b": 1}
    assert louvain.modularity({}, {}) == 0.0
    assert louvain.modularity({("a", "z"): 1.0}, {"a": 0}) == 0.0
    together = louvain.partition(["a", "b"], {("a", "b"): 1.0})
    assert together["a"] == together["b"]


def test_louvain_folds_more_than_once() -> None:
    w: dict[tuple[str, str], float] = {}
    groups = [[f"g{g}n{i}" for i in range(4)] for g in range(6)]
    for g in groups:
        w.update(_clique_weights(g))
    for g in range(6):
        w[graph.pair(groups[g][0], groups[(g + 1) % 6][0])] = 1.0
    nodes = [n for g in groups for n in g]
    part = louvain.partition(nodes, w)
    assert all(part[g[0]] == part[g[3]] for g in groups)


# ---------------------------------------------------------------- partition


def test_two_features_make_two_parts_and_one_cut() -> None:
    nodes, edges = two_features()
    payload = build(nodes, edges)
    placed_once(payload)
    regular = [p for p in payload["parts"] if p["role"] == "part"]
    assert len(regular) == 2
    assert payload["summary"]["cut_links"] == 1 == len(payload["cut_links"])
    assert payload["summary"]["acyclic"] is True and payload["cycles"] == []
    assert regular[0]["imports_from"] == [regular[1]["id"]]
    assert regular[1]["imported_by"] == [regular[0]["id"]]
    assert payload["objective"] == "cohesion" and payload["split_unit"] == "module"


def test_same_answer_whatever_the_input_order() -> None:
    nodes, edges = two_features()
    first = build(nodes, edges)
    rng = random.Random(3)  # noqa: S311 - a reproducible shuffle, not a secret
    for _ in range(4):
        n2, e2 = nodes[:], edges[:]
        rng.shuffle(n2)
        rng.shuffle(e2)
        assert build(n2, e2) == first


def test_small_parts_merge_into_their_best_neighbour() -> None:
    a, ea = clique("a", 1, size=100)
    s, es = clique("s", 1001, n=2, size=10)
    nodes, edges = a + s, ea + es + [edge(s[0], a[1]), edge(s[1], a[2])]
    merged = build(nodes, edges, min_part_lines=50)
    kept = build(nodes, edges, min_part_lines=1)
    assert len([p for p in merged["parts"] if p["role"] == "part"]) == 1
    assert len([p for p in kept["parts"] if p["role"] == "part"]) == 2


def _two_features_and_three_small_pairs() -> tuple[list[dict], list[dict], list[dict]]:
    nodes, edges = two_features()
    small: list[dict] = []
    for i in range(3):
        pair, pair_edges = clique(f"s{i}", 5000 + i * 100, n=2, size=10)
        small += pair
        edges += pair_edges
    return nodes + small, edges, small


def test_groups_below_the_floor_that_link_to_no_part_stay_in_the_file() -> None:
    """A group below the floor merges into the part it has links with. One
    with no link to any other part has nowhere to merge: it stays in the file
    (the facade) instead of being proposed as a module of twenty lines."""
    nodes, edges, small = _two_features_and_three_small_pairs()
    payload = build(nodes, edges)
    placed_once(payload)
    by_role = {p["role"]: p for p in payload["parts"] if p["role"] != "part"}
    assert [p["lines"] for p in payload["parts"] if p["role"] == "part"] == [300, 300]
    assert {u["name"] for u in by_role["facade"]["units"]} == {n["name"] for n in small}
    assert {u["placed_by"] for u in by_role["facade"]["units"]} == {"below_floor"}
    assert payload["summary"]["placed_by_below_floor"] == 6
    assert payload["summary"]["placed_by_same_file_links"] == 6
    assert payload["summary"]["cut_links"] == 1  # staying in the file cuts nothing new


def test_a_floor_of_zero_keeps_every_group_as_a_part() -> None:
    nodes, edges, _ = _two_features_and_three_small_pairs()
    payload = build(nodes, edges, min_part_lines=0)
    assert len([p for p in payload["parts"] if p["role"] == "part"]) == 5
    assert payload["summary"]["placed_by_below_floor"] == 0


def test_a_small_group_that_only_a_hub_uses_joins_the_facade() -> None:
    groups = [clique(f"f{g}", 1 + g * 1000) for g in range(3)]
    nodes = [n for ns, _ in groups for n in ns]
    edges = [e for _, es in groups for e in es]
    parser = node("build_parser", 5000, 5100)
    option = node("add_option", 6000, 6010)
    option_type = node("option_type", 6020, 6030)
    nodes += [parser, option, option_type]
    edges += [edge(parser, ns[0]) for ns, _ in groups]
    edges += [edge(parser, option), edge(option, option_type)]
    payload = build(nodes, edges)
    placed_once(payload)
    facade = next(p for p in payload["parts"] if p["role"] == "facade")
    assert {u["name"] for u in facade["units"]} == {"build_parser", "add_option", "option_type"}
    assert payload["summary"]["cycles"] == 0


def test_hubs_go_to_the_facade_and_the_base() -> None:
    groups = [clique(f"f{g}", 1 + g * 1000) for g in range(4)]
    nodes = [n for ns, _ in groups for n in ns]
    edges = [e for _, es in groups for e in es]
    parser = node("build_parser", 5000, 5100)
    loader = node("load", 6000, 6050)
    helper = node("load_helper", 6100, 6120)
    main_fn = node("main", 7000, 7010)
    nodes += [parser, loader, helper, main_fn]
    for ns, _ in groups:
        edges.append(edge(parser, ns[0]))
        edges.append(edge(ns[1], loader))
    edges += [edge(loader, helper), edge(main_fn, parser)]
    payload = build(nodes, edges)
    placed_once(payload)
    roles = {p["role"]: {u["name"] for u in p["units"]} for p in payload["parts"]}
    assert roles["facade"] == {"build_parser", "main"}
    assert roles["base"] == {"load", "load_helper"}
    assert payload["summary"]["acyclic"] is True


def test_orphans_are_placed_by_fingerprint_or_left_unconnected() -> None:
    nodes, edges = two_features()
    orphan = node("orphan", 3000, 3010)
    lonely = node("lonely", 3100, 3110)
    user = node("user", 1, 5, path="pkg/user.py")
    nodes += [orphan, lonely, user]
    edges += [edge(user, orphan), edge(user, nodes[0])]
    payload = build(nodes, edges)
    placed_once(payload)
    placement = {u["name"]: (p["role"], u["placed_by"]) for p in payload["parts"] for u in p["units"]}
    assert placement["orphan"] == ("part", "fingerprint")
    assert placement["lonely"] == ("unconnected", "none")
    assert payload["summary"]["placed_by_fingerprint"] == 1
    assert payload["summary"]["placed_by_none"] == 1
    first = payload["parts"][0]
    assert first["outside_user_files"] == 1 and first["outside_used_files"] == 0


def test_a_file_with_no_links_is_one_unconnected_part() -> None:
    payload = build([node("a", 1, 5), node("b", 6, 9)], [])
    assert [p["role"] for p in payload["parts"]] == ["unconnected"]
    assert payload["summary"]["louvain_parts"] == 0


def test_part_name_hint_and_empty_part() -> None:
    assert partition.Part("p", "part").name_hint == ""
    assert partition.Part("p", "part").lines == 0


# ---------------------------------------------------------------- cycles


def test_a_cycle_between_parts_is_reported_with_break_candidates() -> None:
    nodes, edges = two_features()
    b0 = nodes[3]
    a1 = nodes[1]
    edges.append(edge(b0, a1, line=9))
    edges.append({**edge(nodes[4], nodes[2], "decorated_by"), "line": 11})
    payload = build(nodes, edges)
    assert payload["summary"]["acyclic"] is False
    (cycle,) = payload["cycles"]
    assert len(cycle["parts"]) == 2
    assert cycle["consequence"] == "lazy_import_fixes"
    assert cycle["break_candidates"][0]["links"] <= cycle["break_candidates"][-1]["links"]
    assert cycle["merged_lines"] == 600
    assert {lk["binds_at"] for lk in cycle["links"]} == {"call", "load"}


@pytest.mark.parametrize(("language", "unit"), [
    ("python", "module"), ("typescript", "es_module"), ("go", "file_same_package"),
    ("rust", "module_same_crate"), ("java", "type_same_package"), ("cpp", "header_source_pair"),
    ("php", "file_autoloaded"), ("cobol", "unknown"), (None, "unknown"),
])
def test_split_unit_per_language(language: str | None, unit: str) -> None:
    assert cycles.split_unit(language) == unit


@pytest.mark.parametrize(("unit", "both", "any_load", "expected"), [
    ("file_same_package", True, True, "none"),
    ("module", True, True, "load_failure"),
    ("module", False, True, "lazy_import_fixes"),
    ("es_module", True, True, "load_failure"),
    ("es_module", False, True, "load_order_hazard"),
    ("es_module", False, False, "none"),
    ("header_source_pair", False, True, "needs_complete_type"),
    ("header_source_pair", False, False, "needs_forward_declaration"),
    ("unknown", False, False, "unknown"),
])
def test_consequence(unit: str, both: bool, any_load: bool, expected: str) -> None:
    assert cycles.consequence(unit, both, any_load) == expected


def test_load_links_both_ways_fail_at_load() -> None:
    links = [Link("a", "b", "extends", 1, "load"), Link("b", "a", "decorated_by", 2, "load"),
             Link("b", "c", "calls", 3, "call"), Link("c", "b", "calls", 4, "call")]
    part_of = {"a": "p1", "b": "p2", "c": "p3"}
    found = cycles.find(cycles.cut_links(links, part_of), part_of, "python", {"p1": 10})
    (cycle,) = found
    assert cycle["parts"] == ["p1", "p2", "p3"]
    assert cycle["consequence"] == "load_failure"
    assert cycle["merged_lines"] == 10


def test_sccs_handle_a_long_chain_and_self_contained_nodes() -> None:
    succ = {str(i): {str(i + 1)} for i in range(50)}
    succ["50"] = {"0"}
    succ["x"] = set()
    comps = cycles._sccs(sorted(succ), succ)
    assert len(comps) == 2 and len(max(comps, key=len)) == 51


# ---------------------------------------------------------------- report and CLI


def test_build_refuses_a_file_the_survey_does_not_hold() -> None:
    with pytest.raises(report.SplitError, match="no definitions"):
        report.build({"nodes": [], "edges": []}, "nope.py")


def _write_map(tmp_path: Path) -> Path:
    nodes, edges = two_features()
    path = tmp_path / "survey.json"
    path.write_text(json.dumps({"schema_version": "x", "view": "behavior_map",
                                "nodes": nodes, "edges": edges}))
    return path


def test_cli_prints_and_writes_the_document(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    survey = _write_map(tmp_path)
    out = tmp_path / "split.json"
    monkeypatch.chdir(tmp_path)
    rc = main(["split-suggest", F, str(tmp_path), "--input", str(survey), "--out", str(out),
               "--format", "json"])
    assert rc == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["view"] == "split_suggest"
    assert printed["schema_version"] == report.SPLIT_SUGGEST_SCHEMA_VERSION
    assert json.loads(out.read_text()) == printed


def test_cli_turns_an_existing_path_into_a_repo_relative_one(
        tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    survey = _write_map(tmp_path)
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "big.py").write_text("")
    monkeypatch.chdir(tmp_path / "pkg")
    rc = main(["split-suggest", "big.py", "--path", str(tmp_path), "--input", str(survey),
               "--format", "json"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["file"] == F
    rc = main(["split-suggest", str(tmp_path.parent / "elsewhere.py"), "--path", str(tmp_path),
               "--input", str(survey)])
    assert rc == 2


def test_cli_exits_2_without_a_survey_or_on_an_unknown_file(
        tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("hypergumbo_core.cli._discover_input_file", lambda root: None)
    assert main(["split-suggest", "x.py", str(tmp_path)]) == 2
    assert "no survey found" in capsys.readouterr().err
    survey = _write_map(tmp_path)
    assert main(["split-suggest", "missing.py", str(tmp_path), "--input", str(survey)]) == 2
    assert "no definitions" in capsys.readouterr().err
