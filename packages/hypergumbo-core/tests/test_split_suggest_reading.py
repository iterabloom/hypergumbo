# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a ``split-suggest`` report tells its reader about the proposal (ADR-0068).

A proposal can be sound as arithmetic and still mislead: a route counted as a
definition, a function "opened" into closures that cannot move, a "break"
that leaves the cycle, a count of cut links that hides that most are the
facade's own, a type listed apart from its methods with no word on what that
costs, a class's two halves given the cost of two modules, and a refusal that
says "no survey" when one of an earlier state is in the cache. Each test here
builds the case by hand and checks what the document and the text say of it.
The helpers are ``test_split_suggest.py``'s.
"""
from __future__ import annotations

import itertools
import json
import os
import random
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import main
from hypergumbo_core.split_suggest import cycles, members, report, text, units
from hypergumbo_core.split_suggest.graph import Link

from test_split_suggest import F, clique, edge, node, two_features


def stand_in(name: str, start: int, end: int, origin: str, protocol_origin: str,
             kind: str = "function") -> dict[str, Any]:
    """A node that marks a site (ADR-0031 Class B): no language, a protocol origin."""
    return {**node(name, start, end, kind=kind), "language": None, "origin": [origin],
            "protocol_origin": protocol_origin, "meta": {"framework_role": "route"}}


# ---------------------------------------------------------------- stand-ins are no definitions


@pytest.mark.parametrize(("origin", "protocol_origin", "kind", "name"), [
    ("route-materializer", "http", "function", "ALL /"),
    ("php", "http", "function", "DELETE /favorites"),
    ("event-sourcing-linker", "event_sourcing", "function", "event_subscriber:error"),
    ("message-dispatch-linker", "message_dispatch", "function", "message_sender:episodes"),
    ("message-queue-linker", "message_queue", "function", "redis:subscribe:new"),
    ("openapi-linker", "openapi", "function", "delete-me"),
    ("grpc-linker", "grpc", "function", "RPC /pkg.Greeter/SayHello"),
    ("http-linker", "http", "call_site", "GET https://example.org/x"),
    ("subprocess-linker", "subprocess_cli", "call_site", "asciinema rec"),
])
def test_a_node_that_stands_in_for_a_site_is_no_definition(
        origin: str, protocol_origin: str, kind: str, name: str) -> None:
    """Whoever made it and wherever it sits: at the top level, with the whole
    file's span (one line past its end, as the route materializer writes it),
    or inside a definition."""
    handler = node("handler", 10, 40)
    top = stand_in(name, 50, 50, origin, protocol_origin, kind)
    whole = stand_in(name + " 2", 1, 301, origin, protocol_origin, kind)
    inside = stand_in(name + " 3", 20, 20, origin, protocol_origin, kind)
    fu = units.file_units([node("big", 1, 300, kind="file"), handler, top, whole, inside], F)
    assert [u.name for u in fu.units] == ["handler"]
    assert fu.stand_ins == 3 and fu.opened_types == []
    assert set(fu.unit_of) == {handler["id"]}


def test_a_definition_that_carries_a_framework_role_is_still_a_unit() -> None:
    """The role is not the test: a proto ``rpc`` is a declaration with a role.
    What marks a stand-in is its protocol origin (ADR-0031), which this has not."""
    rpc = {**node("Greeter.SayHello", 5, 9, kind="method", lang="proto"),
           "meta": {"framework_role": "rpc"}}
    fu = units.file_units([rpc], F)
    assert [u.name for u in fu.units] == ["Greeter.SayHello"] and fu.stand_ins == 0


def test_the_report_counts_stand_ins_and_gives_them_no_line() -> None:
    nodes, edges = two_features()
    marker = stand_in("GET /x", 1, 5001, "route-materializer", "http")
    edges.append(edge(marker, nodes[0], "dispatches_to"))
    payload = report.build({"nodes": nodes + [marker], "edges": edges}, F,
                           source="x\n" * 5000)
    s = payload["summary"]
    assert s["stand_in_nodes"] == 1 and s["units"] == 6
    assert s["lines_in_definitions"] == 600 and s["same_file_links"] == 13
    assert "GET /x" not in text.render(payload)


def test_a_file_of_markers_alone_is_refused_for_what_it_is(
        tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """A routes file holds registrations and no definition: the refusal says
    that, and does not guess at an empty file or an old survey."""
    routes = [stand_in(f"GET /r{i}", i, i, "php", "http") for i in range(1, 4)]
    with pytest.raises(report.SplitError) as refused:
        report.build({"nodes": routes, "edges": []}, F)
    assert refused.value.stand_ins == 3
    survey = tmp_path / "survey.json"
    survey.write_text(json.dumps({"nodes": routes, "edges": []}))
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "big.py").write_text("x\n")
    monkeypatch.chdir(tmp_path)
    assert main(["split-suggest", F, str(tmp_path), "--input", str(survey)]) == 2
    err = capsys.readouterr().err
    assert "the survey records 3 route, event or call-site markers in it" in err
    assert "an empty file" not in err


# ---------------------------------------------------------------- only a type is opened


def _one_function_of_closures() -> list[dict[str, Any]]:
    outer = node("outer", 1, 500)
    inner = [node(f"outer.in{i}", 10 + i * 60, 60 + i * 60) for i in range(8)]
    return [outer, *inner]


def test_a_function_is_never_opened_into_its_nested_functions() -> None:
    """A nested function reads its enclosing function's locals: it cannot move
    to another module, so it is no unit of a split."""
    nodes = _one_function_of_closures()
    fu = units.file_units(nodes, F)
    assert [u.name for u in fu.units] == ["outer"] and fu.opened_types == []
    assert fu.dominant == nodes[0]["id"]
    assert all(fu.unit_of[n["id"]] == nodes[0]["id"] for n in nodes)


@pytest.mark.parametrize("name", ["_iife", "_cb_describe"])
def test_a_wrapper_or_a_callback_that_is_the_whole_file_is_one_function(name: str) -> None:
    """A file wrapped in an immediately-invoked function, and a test file's
    outer ``describe`` callback: the survey records each as one anonymous
    function, and neither is opened (ADR-0068 section 2)."""
    whole = {**node(name, 1, 443, lang="javascript"), "meta": {"anonymous": True}}
    inner = [node(f"f{i}", 2 + i * 44, 44 + i * 44, lang="javascript") for i in range(10)]
    edges = [edge(a, b) for a, b in zip(inner, inner[1:] + inner[:1], strict=True)]
    payload = report.build({"nodes": [whole, *inner], "edges": edges}, F)
    assert payload["opened_types"] == [] and payload["summary"]["units"] == 1
    assert payload["dominant_unit"]["name"] == name
    assert payload["summary"]["verdict"] == "no_split"
    out = text.render(payload)
    assert f"One definition, {name}:" in out and " (function), holds 443 of the 443 lines" in out


@pytest.mark.parametrize("kind", ["class", "struct", "interface", "trait", "enum", "object", "type"])
def test_every_kind_that_holds_members_is_opened(kind: str) -> None:
    holder = node("Big", 1, 1000, kind=kind)
    fu = units.file_units(
        [holder, node("Big.a", 10, 400, kind="method"), node("Big.b", 410, 990, kind="method")], F)
    assert fu.opened_types == ["Big"] and fu.dominant is None


def test_the_report_names_a_definition_that_is_most_of_the_file() -> None:
    payload = report.build({"nodes": _one_function_of_closures(), "edges": []}, F)
    assert payload["dominant_unit"] == {
        "id": payload["parts"][0]["units"][0]["id"], "name": "outer", "kind": "function",
        "lines": 500, "share": 1.0}
    out = text.render(payload)
    assert "One definition, outer:" in out
    assert " (function), holds 500 of the 500 lines in definitions" in out
    assert "does not cut inside a definition" in out


def test_no_dominant_unit_when_none_holds_most_of_the_file_or_it_was_opened() -> None:
    nodes, edges = two_features()
    payload = report.build({"nodes": nodes, "edges": edges}, F)
    assert payload["dominant_unit"] is None
    assert "One definition" not in text.render(payload)
    cls = node("Big", 1, 1000, kind="class")
    opened = report.build({"nodes": [cls, node("Big.a", 10, 400, kind="method"),
                                     node("Big.b", 410, 990, kind="method")], "edges": []}, F)
    assert opened["opened_types"] == ["Big"] and opened["dominant_unit"] is None


def test_a_type_with_one_member_stays_whole_and_is_named_as_dominant() -> None:
    fu = units.file_units([node("Big", 1, 100, kind="class"),
                           node("Big.a", 2, 99, kind="method")], F)
    assert fu.opened_types == [] and fu.dominant == fu.units[0].id


# ---------------------------------------------------------------- what breaks a cycle


def _cycle(weights: dict[tuple[str, str], int], load: frozenset[tuple[str, str]] = frozenset(),
           ) -> dict[str, Any]:
    """The one cycle among parts joined by ``weights[(a, b)]`` links from a to b."""
    links, part_of, n = [], {}, 0
    for (a, b), count in sorted(weights.items()):
        for _ in range(count):
            n += 1
            src, dst = f"{a}.u{n}", f"{b}.v{n}"
            part_of[src], part_of[dst] = a, b
            links.append(Link(src, dst, "calls", n, "load" if (a, b) in load else "call"))
    (found,) = cycles.find(cycles.cut_links(links, part_of), part_of, "python", {})
    return found


def _acyclic_without(weights: dict[tuple[str, str], int], gone: set[tuple[str, str]]) -> bool:
    succ: dict[str, set[str]] = {}
    for a, b in weights:
        if (a, b) not in gone:
            succ.setdefault(a, set()).add(b)
    nodes = sorted({p for pair in weights for p in pair})
    return all(len(c) == 1 for c in cycles._sccs(nodes, succ))


def _gone(found: dict[str, Any]) -> set[tuple[str, str]]:
    return {(b["from_part"], b["to_part"]) for b in found["break_set"]}


def test_the_break_set_of_two_parts_is_the_lighter_direction() -> None:
    found = _cycle({("p1", "p2"): 3, ("p2", "p1"): 1})
    assert found["break_set"] == [
        {"from_part": "p2", "to_part": "p1", "links": 1, "load_links": 0}]


def test_one_light_direction_does_not_break_a_cycle_of_four_parts() -> None:
    """The directions between four parts of hypergumbo's own cli.py. The
    direction with the fewest links (p5 -> p6, one link) breaks nothing: p1 and
    p6 still use each other, and p1 -> p5 -> p3 -> p1 remains."""
    weights = {("p1", "p6"): 5, ("p6", "p1"): 2, ("p1", "p5"): 2, ("p5", "p3"): 2,
               ("p3", "p1"): 2, ("p5", "p6"): 1}
    found = _cycle(weights)
    first = found["break_candidates"][0]
    assert (first["from_part"], first["to_part"], first["links"]) == ("p5", "p6", 1)
    assert not _acyclic_without(weights, {("p5", "p6")})
    assert _acyclic_without(weights, _gone(found))
    assert sum(b["links"] for b in found["break_set"]) == 4
    assert ("p5", "p6") not in _gone(found)


def test_the_break_set_cuts_the_fewest_links_of_any_set_that_leaves_no_cycle() -> None:
    """Against every subset of directions, on graphs drawn at random."""
    rng = random.Random(7)  # noqa: S311 - reproducible test graphs, not a secret
    checked = 0
    for _ in range(60):
        parts = [f"p{i}" for i in range(rng.randint(2, 5))]
        weights = {(a, b): rng.randint(1, 4) for a in parts for b in parts
                   if a != b and rng.random() < 0.6}
        nodes = sorted({p for pair in weights for p in pair})
        succ: dict[str, set[str]] = {}
        for a, b in weights:
            succ.setdefault(a, set()).add(b)
        comps = [c for c in cycles._sccs(nodes, succ) if len(c) > 1]
        if len(comps) != 1 or len(comps[0]) != len(nodes):
            continue                      # one cycle over every part, to compare like with like
        found = _cycle(weights)
        best = min(sum(weights[d] for d in gone)
                   for k in range(1, len(weights) + 1)
                   for gone in itertools.combinations(sorted(weights), k)
                   if _acyclic_without(weights, set(gone)))
        assert _acyclic_without(weights, _gone(found))
        assert sum(b["links"] for b in found["break_set"]) == best
        checked += 1
    assert checked >= 10


def test_between_two_break_sets_of_as_many_links_the_one_with_fewer_at_load_time() -> None:
    weights = {("p1", "p2"): 1, ("p2", "p1"): 1}
    found = _cycle(weights, load=frozenset({("p1", "p2")}))
    assert _gone(found) == {("p2", "p1")} and found["break_set"][0]["load_links"] == 0


def test_no_break_set_above_the_number_of_parts_it_is_computed_for() -> None:
    ring = [f"p{i:02d}" for i in range(cycles.MAX_BREAK_SET_PARTS + 1)]
    weights = dict.fromkeys(zip(ring, ring[1:] + ring[:1], strict=True), 1)
    found = _cycle(weights)
    assert found["break_set"] is None and len(found["parts"]) == len(ring)
    payload = {**_text_payload(), "cycles": [found]}
    out = text.render(payload)
    assert "No set of links to remove was looked for among 13 parts" in out and "break" not in out
    assert "p00, p01, p02" in out          # the parts, in order, as a list


def _text_payload() -> dict[str, Any]:
    nodes, edges = two_features()
    edges.append(edge(nodes[3], nodes[1], line=9))
    return report.build({"nodes": nodes, "edges": edges}, F)


def test_the_text_names_the_links_to_cut_and_calls_nothing_else_a_break() -> None:
    payload = _text_payload()
    (cycle,) = payload["cycles"]
    assert len(cycle["break_set"]) == 1 and cycle["break_set"][0]["links"] == 1
    gone = cycle["break_set"][0]
    out = text.render(payload)
    assert (f"No cycle is left once these links are gone: {gone['from_part']} -> "
            f"{gone['to_part']} (1 link, 0 at load time)") in out
    assert ("part-1, part-2 use each other in a cycle, which works once the side that needs the "
            "other only when its functions run imports it inside those functions") in out
    assert "cheapest break" not in out
    assert "  at load time: the use happens while the file is loaded" in out


# ---------------------------------------------------------------- whose the cut links are


def _hubs() -> tuple[list[dict], list[dict]]:
    groups = [clique(f"f{g}", 1 + g * 1000) for g in range(4)]
    nodes = [n for ns, _ in groups for n in ns]
    edges = [e for _, es in groups for e in es]
    parser, loader = node("build_parser", 5000, 5100), node("load", 6000, 6050)
    nodes += [parser, loader]
    for ns, _ in groups:
        edges.append(edge(parser, ns[0]))
        edges.append(edge(ns[1], loader))
    edges.append(edge(groups[0][0][2], groups[1][0][2]))
    edges.append(edge(parser, loader))        # the facade's own, though it ends in the base
    return nodes, edges


def test_the_summary_says_whose_the_cut_links_are() -> None:
    nodes, edges = _hubs()
    payload = report.build({"nodes": nodes, "edges": edges}, F)
    s = payload["summary"]
    assert (s["cut_links_from_facade"], s["cut_links_into_base"],
            s["cut_links_between_parts"]) == (5, 4, 1)
    assert s["cut_links"] == 10
    roles = {p["role"]: {u["name"] for u in p["units"]} for p in payload["parts"]}
    assert roles["facade"] == {"build_parser"} and roles["base"] == {"load"}
    assert ("10 of 34 same-file links would become imports: 5 are the facade's own, "
            "4 lead into the base, 1 runs between the other parts.") in text.render(payload)


def test_the_breakdown_counts_one_of_a_thing_in_the_singular_and_skips_what_is_none() -> None:
    summary = {"cut_links_from_facade": 1, "cut_links_into_base": 0, "cut_links_between_parts": 2}
    assert text._whose(summary) == ": 1 is the facade's own, 2 run between the other parts."
    summary = {"cut_links_from_facade": 0, "cut_links_into_base": 1, "cut_links_between_parts": 0}
    assert text._whose(summary) == ": 1 leads into the base, 0 run between the other parts."


def test_no_breakdown_when_the_proposal_has_no_facade_and_no_base() -> None:
    nodes, edges = two_features()
    payload = report.build({"nodes": nodes, "edges": edges}, F)
    s = payload["summary"]
    assert (s["cut_links_from_facade"], s["cut_links_into_base"],
            s["cut_links_between_parts"]) == (0, 0, 1)
    assert "1 of 13 same-file links would become imports.\n" in text.render(payload)


# ---------------------------------------------------------------- a type apart from its members


def _type_and_methods(lang: str) -> tuple[list[dict], list[dict]]:
    """A 10-line type and two families of three methods; nothing links the families."""
    holder = node("Parser", 1, 10, kind="struct", lang=lang)
    sep = "::" if lang == "rust" else "."
    fam_a = [node(f"Parser{sep}a{i}", 100 + i * 100, 199 + i * 100, kind="method", lang=lang)
             for i in range(3)]
    fam_b = [node(f"Parser{sep}b{i}", 1000 + i * 100, 1099 + i * 100, kind="method", lang=lang)
             for i in range(3)]
    edges = [edge(a, b) for fam in (fam_a, fam_b) for a in fam for b in fam if a is not b]
    edges += [edge(holder, m, "contains") for m in fam_a + fam_b]
    edges.append(edge(fam_a[0], holder, "instantiates"))
    return [holder, *fam_a, *fam_b], edges


def test_a_rust_type_apart_from_its_methods_is_listed_with_what_it_costs() -> None:
    nodes, edges = _type_and_methods("rust")
    payload = report.build({"nodes": nodes, "edges": edges}, F)
    apart = payload["types_apart"]
    assert apart["cost"] == "wider_field_visibility"
    (one,) = apart["types"]
    assert (one["name"], one["members"], one["members_elsewhere"]) == ("Parser", 6, 3)
    assert one["part"] == "part-1" and one["elsewhere"] == {"part-2": 3}
    assert payload["summary"]["types_apart_from_members"] == 1
    out = text.render(payload)
    assert "Types apart from their members" in out
    assert "- Parser:1 (part-1): 3 of 6 members elsewhere: part-2 3" in out
    assert "pub(super)" in out


def test_in_go_the_same_shape_costs_nothing_and_elsewhere_it_is_not_known() -> None:
    nodes, edges = _type_and_methods("go")
    go = report.build({"nodes": nodes, "edges": edges}, F)
    assert go["types_apart"]["cost"] == "none" and len(go["types_apart"]["types"]) == 1
    assert "share its names" in text.render(go)
    nodes, edges = _type_and_methods("swift")
    other = report.build({"nodes": nodes, "edges": edges}, F)
    assert other["types_apart"]["cost"] == "unknown"
    assert "not known to this command" in text.render(other)


def test_no_section_when_every_type_sits_with_its_members() -> None:
    nodes, edges = two_features()
    payload = report.build({"nodes": nodes, "edges": edges}, F)
    assert payload["types_apart"] == {"cost": "unknown", "types": []}
    assert payload["summary"]["types_apart_from_members"] == 0
    assert "Types apart" not in text.render(payload)


def test_members_apart_reads_only_contains_edges_from_a_type_that_is_a_unit() -> None:
    """Not from a function, not from an opened type (the report already says it
    was opened), not an edge that leaves the file, and never the same unit."""
    nodes, edges = _type_and_methods("rust")
    holder, first = nodes[0], nodes[1]
    fu = units.file_units(nodes, F)
    part_of = {u.id: "part-1" for u in fu.units}
    part_of[first["id"]] = "part-2"
    noise = [edge(first, nodes[2], "contains"),                       # a method is no holder
             edge(holder, node("far", 1, 2, path="other.rs"), "contains"),
             edge(holder, holder, "contains"),
             {"src": 3, "dst": None, "type": "contains"}]
    got = members.apart(members.held(edges + noise, fu), fu, part_of)
    assert [(t["name"], t["members"], t["members_elsewhere"]) for t in got] == [("Parser", 6, 1)]
    fu.units[0].opened = True
    assert members.apart(members.held(edges, fu), fu, part_of) == []


# ---------------------------------------------------------------- the members of one opened type


def _one_class_two_halves(lang: str = "python") -> tuple[list[dict], list[dict]]:
    cls = node("Executor", 1, 2000, kind="class", lang=lang)
    left = [node(f"Executor.l{i}", 10 + i * 100, 100 + i * 100, kind="method", lang=lang)
            for i in range(3)]
    right = [node(f"Executor.r{i}", 1000 + i * 100, 1090 + i * 100, kind="method", lang=lang)
             for i in range(3)]
    edges = [edge(a, b) for half in (left, right) for a in half for b in half if a is not b]
    edges += [edge(left[0], right[0]), edge(right[1], left[1])]
    return [cls, *left, *right], edges


def test_a_cycle_between_members_of_one_opened_type_is_no_import_cycle() -> None:
    """Two halves of a Python class that call each other through ``self``
    need no import of one another, whatever they become."""
    nodes, edges = _one_class_two_halves()
    payload = report.build({"nodes": nodes, "edges": edges}, F)
    (cycle,) = payload["cycles"]
    assert cycle["consequence"] == "within_one_type"
    owners = {u["name"]: u["member_of"] for p in payload["parts"] for u in p["units"]}
    assert owners["Executor"] is None
    assert set(owners.values()) == {None, nodes[0]["id"]}
    out = text.render(payload)
    assert ("Opened into their members: Executor. Its own declaration and constructors stay in "
            "the file (the facade), with what uses them. A part that holds members of an opened "
            "type would be a new type (a helper, a mixin), and its members reach what stays "
            "behind through an instance.\n") in out


def test_a_cycle_that_also_runs_through_a_module_level_function_keeps_the_modules_cost() -> None:
    nodes, edges = _one_class_two_halves()
    cls, left, right = nodes[0], nodes[1:4], nodes[4:7]
    helper = node("helper", 2001, 2300)
    edges += [edge(helper, left[2]), edge(right[2], helper), edge(left[0], helper)]
    payload = report.build({"nodes": [*nodes, helper], "edges": edges}, F, min_part_lines=0)
    assert {c["consequence"] for c in payload["cycles"]} == {"lazy_import_fixes"}
    assert {u["member_of"] for p in payload["parts"] for u in p["units"]} == {None, cls["id"]}


def test_where_a_part_is_a_type_already_the_report_still_says_it_is_a_new_one() -> None:
    """A reader of a Java report: "Rust reports a type apart from its members;
    Java is silent, though most members leave the class"."""
    nodes, edges = _one_class_two_halves("java")
    payload = report.build({"nodes": nodes, "edges": edges}, F)
    assert payload["cycles"][0]["consequence"] == "none"
    out = text.render(payload)
    assert "would be a new type (a helper, a mixin), and its members reach what stays" in out


def test_a_type_opened_inside_an_opened_type_belongs_to_the_outer_one() -> None:
    outer = node("Outer", 1, 1000, kind="class")
    inner = node("Outer.Inner", 2, 999, kind="class")
    a, b = node("Outer.Inner.a", 10, 400, kind="method"), node("Outer.Inner.b", 410, 990,
                                                                kind="method")
    extra = node("Outer.z", 1000, 1000, kind="variable")
    fu = units.file_units([outer, inner, a, b, extra], F)
    assert fu.opened_types == ["Outer", "Outer.Inner"]
    assert {fu.owner_of[n["id"]] for n in (outer, inner, a, b)} == {outer["id"]}


# ---------------------------------------------------------------- a survey of another state


def _cache_a_survey(repo: Path, monkeypatch: pytest.MonkeyPatch, cache: Path,
                    state: str, identity: str = "id0", when: float = 1_800_000_000.0) -> Path:
    """Write a survey where one of another state of ``repo`` would be cached."""
    from hypergumbo_core.sketch_embeddings import _get_results_cache_dir

    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    current = _get_results_cache_dir(repo)
    suffix = current.parent.name[16:]
    home = current.parent.parent / (state + suffix) / identity
    home.mkdir(parents=True, exist_ok=True)
    survey = home / "survey.json"
    nodes, edges = two_features()
    survey.write_text(json.dumps({"nodes": nodes, "edges": edges}))
    os.utime(survey, (when, when))
    return survey


def test_the_refusal_names_the_survey_of_an_earlier_state(
        tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Any edit to any file changes the key the cached survey is found under.
    The survey made before the edit is still in the cache: the message says
    so and names it, the newest first, so ``--input`` can read it."""
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "big.py").write_text("x = 1\n")
    older = _cache_a_survey(repo, monkeypatch, tmp_path / "cache", "a" * 16, when=1_700_000_000.0)
    newer = _cache_a_survey(repo, monkeypatch, tmp_path / "cache", "b" * 16)
    monkeypatch.chdir(repo)
    assert main(["split-suggest", F, str(repo)]) == 2
    err = capsys.readouterr().err
    assert f"no survey of {repo} as it is now" in err
    assert str(newer) in err and str(older) not in err
    assert "--input" in err and "2027-01-15" in err
    assert main(["split-suggest", F, str(repo), "--input", str(newer)]) == 0
    assert "6 definitions" in capsys.readouterr().out


def test_a_repository_never_surveyed_keeps_the_plain_refusal(
        tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("x = 1\n")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.chdir(repo)
    assert main(["split-suggest", "a.py", str(repo)]) == 2
    err = capsys.readouterr().err
    assert f"no survey found for {repo}" in err and "as it is now" not in err


def test_surveys_of_other_states_skip_other_run_settings_and_what_is_no_survey(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the same run settings (the key's suffix: backends, traced
    dependencies, catalogues, config) count; a folder with no survey in it,
    a stray file and the present state's own folder do not."""
    from hypergumbo_core import sketch_embeddings

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("x = 1\n")
    cache = tmp_path / "cache"
    found = _cache_a_survey(repo, monkeypatch, cache, "c" * 16)
    results = found.parent.parent.parent
    current = sketch_embeddings._get_results_cache_dir(repo)
    other_settings = results / (current.parent.name + "-scip_python") / "id0"
    other_settings.mkdir(parents=True)
    (other_settings / "survey.json").write_text("{}")
    (results / ("d" * 16 + current.parent.name[16:]) / "empty").mkdir(parents=True)
    (results / "stray.txt").write_text("x")
    (results / ("e" * 16 + current.parent.name[16:])).mkdir()
    ((results / ("e" * 16 + current.parent.name[16:])) / "file.txt").write_text("x")
    assert sketch_embeddings.surveys_of_other_states(repo) == [found]
    same_state_other_build = current.parent / "id-older"
    same_state_other_build.mkdir()
    (same_state_other_build / "survey.json").write_text("{}")
    os.utime(same_state_other_build / "survey.json", (1_900_000_000.0, 1_900_000_000.0))
    assert sketch_embeddings.surveys_of_other_states(repo) == [
        same_state_other_build / "survey.json", found]


def test_surveys_of_other_states_is_empty_when_the_cache_cannot_be_read(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hypergumbo_core import sketch_embeddings

    def refuse(_root: Path, **_how: object) -> Path:
        raise OSError("no cache")

    monkeypatch.setattr(sketch_embeddings, "_get_results_cache_dir", refuse)
    assert sketch_embeddings.surveys_of_other_states(tmp_path) == []
    assert sketch_embeddings.surveys_under_other_settings(tmp_path) == []


def test_the_refusal_names_a_survey_of_this_tree_made_with_other_backends(
        tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Third trial: a survey made with `--backend tree-sitter` a minute ago,
    and a read command with the default backends said "no survey found ...
    run 'hypergumbo survey'". The survey is in the cache under the same tree
    state and another set of backends: the message names it."""
    from hypergumbo_core import sketch_embeddings

    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "big.py").write_text("x = 1\n")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    current = sketch_embeddings._get_results_cache_dir(repo, create=False)
    state, settings = current.parent.name[:16], current.parent.name[16:]
    other = current.parent.parent / (state + settings + "-scip_python+scip_typescript") / "id0"
    other.mkdir(parents=True)
    nodes, edges = two_features()
    (other / "survey.json").write_text(json.dumps({"nodes": nodes, "edges": edges}))
    elsewhere = current.parent.parent / ("9" * 16 + settings + "-scip_java") / "id0"
    elsewhere.mkdir(parents=True)                       # another tree state and other settings
    (elsewhere / "survey.json").write_text("{}")
    (current.parent.parent / "stray.txt").write_text("x")
    assert sketch_embeddings.surveys_under_other_settings(repo) == [other / "survey.json"]
    monkeypatch.chdir(repo)
    assert main(["split-suggest", F, str(repo)]) == 2
    err = capsys.readouterr().err
    assert f"no survey of {repo} made with this command's backends and settings" in err
    assert str(other / "survey.json") in err and "(-scip_python+scip_typescript)" in err
    assert "--input" in err and str(elsewhere) not in err
    assert main(["split-suggest", F, str(repo), "--input", str(other / "survey.json")]) == 0
