# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for compiling a role-view spec over a behavior map.

The fixture is a small hand-made survey: a CLI ``main``, an HTTP route, a
chain of helpers, a class and its method, one external library call, a test,
and a package's ``__init__.py`` file node. Every test asks one property of
the compiled :class:`ViewGraph` (who is a landmark, what is cut and counted,
which roads join the shown places) rather than comparing whole outputs.
"""
from __future__ import annotations

from typing import Any

import pytest

from hypergumbo_core import role_view_select as rvs
from hypergumbo_core.role_view_select import (
    IoHit,
    ViewError,
    build_view,
    node_frameworks,
)
from hypergumbo_core.role_view_spec import parse_spec


def _node(name: str, kind: str = "function", path: str = "app/util.py",
          line: int = 1, tier: str = "first_party", language: str = "python",
          meta: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "id": f"python:{path}:{line}:{name}:{kind}", "name": name, "kind": kind,
        "language": language, "path": path,
        "span": {"start_line": line, "end_line": line + 1, "start_col": 0,
                 "end_col": 0},
        "supply_chain": {"tier_name": tier}, "meta": meta or {},
    }


MAIN = _node("main", path="app/cli.py", line=10)
ROUTE = _node("show", path="app/web.py", line=5,
              meta={"concepts": [{"framework": "flask"}, {"framework": "flask"},
                                 "junk", {"framework": ""}]})
HELPER = _node("helper", line=20)
DEEP = _node("deep", line=40)
STORE = _node("Store", kind="class", path="app/store.py", line=1)
SAVE = _node("save", kind="method", path="app/store.py", line=3)
EXT = _node("get", path="<external>", tier="external_dep")
TEST = _node("test_main", path="tests/test_cli.py", line=1)
INIT = _node("__init__", kind="file", path="app/__init__.py", line=1)
TOP_MOD = _node("tool", path="tool.py", line=1, language="shell")
ALL = [MAIN, ROUTE, HELPER, DEEP, STORE, SAVE, EXT, TEST, INIT, TOP_MOD]


def _edge(src: dict[str, Any], dst: dict[str, Any], type_: str = "calls",
          line: int | None = None, **meta: Any) -> dict[str, Any]:
    edge: dict[str, Any] = {"src": src["id"], "dst": dst["id"], "type": type_,
                            "meta": meta}
    if line is not None:
        edge["line"] = line
    return edge


EDGES = [
    _edge(MAIN, HELPER, line=13), _edge(MAIN, HELPER, line=11),
    _edge(MAIN, HELPER),
    _edge(HELPER, DEEP, line=22), _edge(DEEP, SAVE, line=41),
    _edge(ROUTE, SAVE, line=6), _edge(SAVE, EXT, line=4),
    _edge(MAIN, STORE, "instantiates", line=12),
    _edge(TEST, MAIN, line=2), _edge(INIT, HELPER, "imports"),
    _edge(SAVE, STORE, "reads_field", access_mode="write"),
    _edge(MAIN, MAIN, line=15),
    {"src": "", "dst": "x", "type": "calls"},
]

SURVEY: dict[str, Any] = {
    "nodes": ALL + ["not-a-node", {"name": "no id"}],
    "edges": EDGES,
    "entrypoints": [
        {"kind": "main_function", "symbol_id": MAIN["id"]},
        {"kind": "http_route", "symbol_id": ROUTE["id"]},
        {"kind": "no_such_kind", "symbol_id": HELPER["id"]},
        {"kind": "cli_command"},
    ],
}


def _spec(**doc: Any) -> Any:
    doc.setdefault("name", "t")
    return parse_spec(doc, "t.yaml")


def _ids(view: Any) -> set[str]:
    return {n.id for n in view.nodes}


def test_universe_hides_tests_by_default() -> None:
    view = build_view(SURVEY, _spec(landmarks={"top_by_centrality": 50}))
    assert TEST["id"] not in _ids(view)
    assert MAIN["id"] in _ids(view)
    assert view.population.universe == len(ALL) - 1


def test_entrypoint_roles_become_landmarks_with_their_role() -> None:
    view = build_view(SURVEY, _spec(
        landmarks={"entrypoint_roles": ["program_start"]}, connect="direct"))
    assert _ids(view) == {MAIN["id"]}
    (node,) = view.nodes
    assert node.entry_role == "program_start"
    assert node.source == "entrypoint"


def test_seed_resolution_and_required_seed() -> None:
    with pytest.raises(ViewError, match="needs a starting symbol"):
        build_view(SURVEY, _spec(seed="required"))
    with pytest.raises(ViewError, match="no symbol matches 'nothing_here'"):
        build_view(SURVEY, _spec(seed="optional"), entry="nothing_here")
    view = build_view(SURVEY, _spec(seed="optional", landmarks={"seeds": ["main"]}),
                      entry="main")
    assert view.seeds == [MAIN["id"]]
    assert view.nodes[0].source == "seed"
    assert view.entry == "main"


def test_seed_outside_universe_is_still_shown() -> None:
    view = build_view(SURVEY, _spec(seed="optional",
                                    select={"symbol_kinds": ["class"]}),
                      entry="test_main")
    assert TEST["id"] in _ids(view)


def test_too_many_seeds_keeps_the_most_central(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rvs, "MAX_SEEDS", 2)
    view = build_view(SURVEY, _spec(seed="optional"), entry="e")
    assert len(view.seeds) == 2
    assert view.population.seeds_dropped > 0
    assert view.population.seeds_matched == 2 + view.population.seeds_dropped
    assert any("most central were kept" in n for n in view.notes)


def test_reverse_slice_finds_callers_and_notes_hop_limit() -> None:
    view = build_view(SURVEY, _spec(
        seed="required", connect="direct",
        landmarks={"slice": {"direction": "reverse", "max_hops": 1}}),
        entry="save")
    ids = _ids(view)
    assert {SAVE["id"], DEEP["id"], ROUTE["id"]} <= ids
    assert HELPER["id"] not in ids
    assert any("stopped at a limit" in n for n in view.notes)


def test_forward_slice_follows_admitted_edges_only() -> None:
    view = build_view(SURVEY, _spec(
        seed="required", select={"edge_types": ["calls"]},
        landmarks={"slice": {"direction": "forward", "max_hops": 4}}),
        entry="main")
    ids = _ids(view)
    assert {HELPER["id"], DEEP["id"], SAVE["id"], EXT["id"]} <= ids
    assert STORE["id"] not in ids


def test_always_include_by_glob_and_kind() -> None:
    by_glob = build_view(SURVEY, _spec(
        landmarks={"always_include": {"path_globs": ["**/__init__.py"]}}))
    assert _ids(by_glob) == {INIT["id"]}
    by_both = build_view(SURVEY, _spec(landmarks={"always_include": {
        "path_globs": ["app/**"], "symbol_kinds": ["class"]}}))
    assert _ids(by_both) == {STORE["id"]}


def test_select_filters() -> None:
    def ids(**select: Any) -> set[str]:
        return _ids(build_view(SURVEY, _spec(
            select=select, landmarks={"top_by_centrality": 50})))

    assert ids(tiers=["external_dep"]) == {EXT["id"]}
    assert ids(languages=["shell"]) == {TOP_MOD["id"]}
    assert ids(path_globs=["app/store.py"]) == {STORE["id"], SAVE["id"]}
    assert ids(frameworks=["flask"]) == {ROUTE["id"]}
    hidden = _ids(build_view(SURVEY, _spec(
        suppress={"hide_supply_chain_tiers": ["external_dep"]},
        landmarks={"top_by_centrality": 50})))
    assert EXT["id"] not in hidden


def test_tests_shown_when_not_hidden() -> None:
    view = build_view(SURVEY, _spec(suppress={"hide_tests": False},
                                    landmarks={"top_by_centrality": 50}))
    assert TEST["id"] in _ids(view)


def test_size_cap_and_percentile_are_counted() -> None:
    view = build_view(SURVEY, _spec(landmarks={"top_by_centrality": 50},
                                    suppress={"max_nodes": 3}))
    assert len(view.nodes) == 3
    assert view.population.dropped_for_size == view.population.landmarks - 3
    pct = build_view(SURVEY, _spec(seed="optional",
                                   landmarks={"top_by_centrality": 50},
                                   suppress={"hide_below_centrality_percentile": 0.9}),
                     entry="tool")
    assert pct.population.hidden_below_percentile > 0
    assert TOP_MOD["id"] in _ids(pct), "a seed is never cut by the percentile"


def test_direct_edges_dedup_keep_first_line_and_skip_self_loops() -> None:
    view = build_view(SURVEY, _spec(connect="direct",
                                    landmarks={"top_by_centrality": 50}))
    calls = [e for e in view.edges if e.src == MAIN["id"] and e.dst == HELPER["id"]]
    assert len(calls) == 1 and calls[0].line == 11
    assert not any(e.src == e.dst for e in view.edges)
    write = [e for e in view.edges if e.type == "reads_field"]
    assert write and write[0].access_mode == "write"


def test_access_mode_filter() -> None:
    view = build_view(SURVEY, _spec(connect="direct",
                                    select={"access_modes": ["write"]},
                                    landmarks={"top_by_centrality": 50}))
    assert [e.type for e in view.edges] == ["reads_field"]


def test_trails_join_landmarks_through_hidden_places() -> None:
    view = build_view(SURVEY, _spec(
        landmarks={"entrypoint_roles": ["program_start", "request_ingress"],
                   "seeds": ["save"]},
        seed="optional"))
    trails = [e for e in view.edges if e.type == "trail"]
    assert any(e.src == MAIN["id"] and e.dst == SAVE["id"] and e.hops == 2
               for e in trails)
    direct = [e for e in view.edges if e.type == "calls"]
    assert any(e.src == ROUTE["id"] and e.dst == SAVE["id"] for e in direct)
    assert not any(e.src == ROUTE["id"] and e.dst == SAVE["id"] for e in trails)


def test_trails_stop_outside_the_universe_and_past_the_hop_limit(
        monkeypatch: pytest.MonkeyPatch) -> None:
    outside = build_view(SURVEY, _spec(
        select={"path_globs": ["app/cli.py", "app/store.py"]},
        landmarks={"top_by_centrality": 50}))
    assert not any(e.type == "trail" for e in outside.edges)
    monkeypatch.setattr(rvs, "TRAIL_HOPS", 0)
    short = build_view(SURVEY, _spec(seed="optional", landmarks={"seeds": ["save"]}),
                       entry="main")
    assert not any(e.type == "trail" for e in short.edges)


def test_trail_visit_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rvs, "_TRAIL_VISIT_CAP", 1)
    view = build_view(SURVEY, _spec(seed="optional", landmarks={"seeds": ["save"]}),
                      entry="main")
    assert not any(e.type == "trail" for e in view.edges)


def test_io_hits_annotate_or_add_call_edges() -> None:
    hits = [IoHit(SAVE["id"], EXT["id"], "net_send", "requests.get"),
            IoHit(ROUTE["id"], EXT["id"], "net_send", "requests.get"),
            IoHit(HELPER["id"], EXT["id"], "subprocess", "subprocess.run")]
    view = build_view(SURVEY, _spec(connect="direct",
                                    landmarks={"io_boundaries": ["net_send"]}),
                      io_hits=hits)
    ids = _ids(view)
    assert {SAVE["id"], ROUTE["id"], EXT["id"]} <= ids
    assert HELPER["id"] not in ids
    by_pair = {(e.src, e.dst): e for e in view.edges}
    assert by_pair[(SAVE["id"], EXT["id"])].line == 4
    assert by_pair[(SAVE["id"], EXT["id"])].io_boundary == "net_send"
    assert by_pair[(ROUTE["id"], EXT["id"])].io_boundary == "net_send"
    node = next(n for n in view.nodes if n.id == SAVE["id"])
    assert node.io == ("net_send",)
    assert node.source == "io"


def test_untested_marking_and_note() -> None:
    view = build_view(SURVEY, _spec(landmarks={"top_by_centrality": 50}))
    by_id = {n.id: n for n in view.nodes}
    assert not by_id[MAIN["id"]].untested
    assert not by_id[HELPER["id"]].untested
    assert by_id[ROUTE["id"]].untested
    assert not by_id[STORE["id"]].untested, "classes are not marked"
    assert view.population.untested_marked >= 1
    assert any(n.startswith("dashed outline") for n in view.notes)


def test_empty_view_says_so() -> None:
    view = build_view(SURVEY, _spec(select={"languages": ["cobol"]}))
    assert view.nodes == [] and view.edges == []
    assert any("nothing in this survey matched" in n for n in view.notes)
    assert not any(n.startswith("dashed") for n in view.notes)


@pytest.mark.parametrize("group_by, node, expected", [
    ("none", MAIN, ""),
    ("supply_chain_tier", EXT, "external_dep"),
    ("language", TOP_MOD, "shell"),
    ("framework", ROUTE, "flask"),
    ("framework", MAIN, "(no framework)"),
    ("file", MAIN, "app/cli.py"),
    ("file", EXT, "(external_dep)"),
    ("package", MAIN, "app"),
    ("package", TOP_MOD, "."),
])
def test_grouping(group_by: str, node: dict[str, Any], expected: str) -> None:
    view = build_view(SURVEY, _spec(group_by=group_by, suppress={"hide_tests": False},
                                    landmarks={"top_by_centrality": 50}))
    assert next(n for n in view.nodes if n.id == node["id"]).group == expected


def test_group_falls_back_for_missing_fields() -> None:
    bare = {"id": "x:1", "name": "x", "kind": "function"}
    survey = {"nodes": [bare], "edges": []}
    for group_by, expected in (("language", "(unknown)"), ("file", "(no file)")):
        view = build_view(survey, _spec(group_by=group_by,
                                        landmarks={"top_by_centrality": 5}))
        assert view.nodes[0].group == expected
        assert view.nodes[0].line is None


def test_node_frameworks_and_missing_meta() -> None:
    assert node_frameworks(ROUTE) == ("flask",)
    assert node_frameworks({"meta": None}) == ()
