# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the third trial of ``split-suggest`` changed (ADR-0068; 2026-12-23).

Each case is built by hand from what the trial saw on real files: an opened
type's own declaration and its constructors listed as movable members, a
type "apart" from members while itself not placed, two nodes on the very same
lines counted as two definitions, a dominant definition named at 43%, calls
listed as naming a definition here that the survey ties to another module,
an annotation read as a use, a partly parsed file with no word of it. The
helpers are ``test_split_suggest.py``'s.
"""
from __future__ import annotations

from typing import Any

import pytest

from hypergumbo_core.split_suggest import partition, report, text, units

from test_split_suggest import F, edge, node

J = "Big.java"


def jnode(name: str, start: int, end: int, kind: str = "method", lang: str = "java",
          path: str = J, **extra: Any) -> dict[str, Any]:
    return node(name, start, end, kind=kind, lang=lang, path=path, **extra)


def one_class(lang: str = "java", ctor: tuple[str, str] = ("Big.Big", "constructor"),
              path: str = J) -> tuple[list[dict], list[dict], dict[str, dict]]:
    """One class of 1,000 lines: a constructor, two clusters of three methods of
    100 lines that call each other, and ``Big.make``, which builds the class."""
    n = {"Big": jnode("Big", 1, 1000, kind="class", lang=lang, path=path),
         "ctor": jnode(ctor[0], 10, 39, kind=ctor[1], lang=lang, path=path),
         "make": jnode("Big.make", 40, 49, lang=lang, path=path)}
    edges = []
    for prefix, start in (("a", 100), ("b", 500)):
        ms = [jnode(f"Big.{prefix}{i}", start + i * 100, start + i * 100 + 99, lang=lang, path=path)
              for i in range(3)]
        for i, m in enumerate(ms):
            n[f"{prefix}{i}"] = m
        edges += [edge(x, y) for x in ms for y in ms if x is not y]
    edges += [edge(n["ctor"], n["a0"], line=12), edge(n["make"], n["Big"], "instantiates", line=41)]
    return list(n.values()), edges, n


# ---------------------------------------------------------------- an opened type stays


@pytest.mark.parametrize(("lang", "ctor", "path"), [
    ("java", ("Big.Big", "constructor"), "Big.java"),
    ("python", ("Big.__init__", "method"), "big.py"),
    ("php", ("Big.__construct", "method"), "Big.php"),
    ("typescript", ("Big.constructor", "method"), "big.ts"),
    ("cpp", ("Big::Big", "method"), "big.h"),
])
def test_a_constructor_is_part_of_its_opened_type(lang: str, ctor: tuple[str, str], path: str) -> None:
    """The code that runs on construction cannot move to a helper type, so it is
    no unit: its lines and its links are the type's own (trial 3: 554 of 1,969
    constructors sat in another part than their type)."""
    nodes, _, n = one_class(lang, ctor, path)
    if lang == "cpp":
        for x in nodes:
            x["name"] = x["name"].replace(".", "::")
    fu = units.file_units(nodes, path)
    assert fu.opened_types == [n["Big"]["name"]]
    assert n["ctor"]["id"] not in {u.id for u in fu.units}
    assert fu.unit_of[n["ctor"]["id"]] == n["Big"]["id"]
    own = next(u for u in fu.units if u.opened)
    assert own.lines == 1000 - 10 - 600          # its span less make and the six methods
    assert n["ctor"]["id"] in own.node_ids and n["ctor"]["id"] not in fu.owner_of


def test_a_method_with_another_languages_constructor_name_is_a_member() -> None:
    """``constructor`` is Python's name for nothing: it moves like any method."""
    nodes, _, n = one_class("python", ("Big.constructor", "method"), "big.py")
    fu = units.file_units(nodes, "big.py")
    assert n["ctor"]["id"] in {u.id for u in fu.units}


def test_a_type_with_fewer_than_two_members_besides_constructors_stays_whole() -> None:
    cls = jnode("Big", 1, 1000, kind="class")
    fu = units.file_units([cls, jnode("Big.Big", 10, 400, kind="constructor"),
                           jnode("Big.Big", 410, 800, kind="constructor"), jnode("Big.run", 810, 990)], J)
    assert fu.opened_types == [] and [u.name for u in fu.units] == ["Big"]
    assert fu.dominant == cls["id"]


def test_an_opened_types_own_unit_is_in_the_facade_with_what_uses_it() -> None:
    """The facade is the module left at the file's path, and the opened type
    is what is left: its own unit sits there, with every unit that uses it,
    so no part has to import the file it came out of (trial 3: in 2,384 of
    2,673 files it sat in ``unconnected``, "not placed")."""
    nodes, edges, n = one_class()
    d = report.build({"nodes": nodes, "edges": edges}, J)
    part_of = {u["id"]: p["id"] for p in d["parts"] for u in p["units"]}
    by = {u["id"]: u for p in d["parts"] for u in p["units"]}
    assert part_of[n["Big"]["id"]] == "facade" and part_of[n["make"]["id"]] == "facade"
    assert by[n["Big"]["id"]]["placed_by"] == "opened_type"
    assert by[n["make"]["id"]]["placed_by"] == "same_file_links"
    assert d["summary"]["placed_by_opened_type"] == 1
    assert {part_of[n[k]["id"]] for k in ("a0", "a1", "a2")} == {"part-1"}
    assert {part_of[n[k]["id"]] for k in ("b0", "b1", "b2")} == {"part-2"}
    # the constructor's call of a0 is the facade's own link
    assert d["summary"]["cut_links_from_facade"] == 1 and d["summary"]["cut_links_between_parts"] == 0
    assert d["summary"]["cycles"] == 0
    said = text.render(d)
    assert "Opened into their members: Big." in said
    assert "own declaration and constructors stay in the file" in said


def test_an_opened_type_with_no_link_is_in_the_facade_not_unconnected() -> None:
    nodes, edges, n = one_class()
    edges = [e for e in edges if n["Big"]["id"] not in (e["src"], e["dst"]) and e["src"] != n["ctor"]["id"]]
    d = report.build({"nodes": nodes, "edges": edges}, J)
    part_of = {u["id"]: p["id"] for p in d["parts"] for u in p["units"]}
    assert part_of[n["Big"]["id"]] == "facade"
    assert d["summary"]["placed_by_none"] == 1          # Big.make, which now names nothing
    assert d["summary"]["units"] == sum(d["summary"][k] for k in d["summary"] if k.startswith("placed_by_"))


def test_an_opened_type_is_never_in_the_base() -> None:
    """Three clusters each build the type: it would be a base hub. It stays in
    the facade, and the clusters that build it come with it."""
    cls = jnode("Big", 1, 2000, kind="class")
    nodes, edges = [cls], []
    for k, start in enumerate((100, 700, 1300)):
        ms = [jnode(f"Big.{'abc'[k]}{i}", start + i * 100, start + i * 100 + 99) for i in range(3)]
        nodes += ms
        edges += [edge(x, y) for x in ms for y in ms if x is not y] + [edge(ms[0], cls, "instantiates")]
    grouping = partition.group(
        __import__("hypergumbo_core.split_suggest.graph", fromlist=["build"]).build(
            nodes, edges, units.file_units(nodes, J)),
        frozenset({cls["id"]}))
    assert cls["id"] in grouping.facade and cls["id"] not in grouping.base


# ---------------------------------------------------------------- the very same lines


def cols(n: dict[str, Any], first: int, last: int) -> dict[str, Any]:
    n["span"].update(start_col=first, end_col=last)
    return n


def test_two_nodes_on_the_very_same_lines_are_one_unit_named_after_the_outer() -> None:
    """``export const ajax = (() => { ... })();``: the variable and the function
    assigned to it (rxjs ajax.ts, lines 268-287). The inner calls land on one
    unit, and the 20 lines count once."""
    var = cols(node("ajax", 268, 287, kind="variable", lang="typescript"), 13, 4)
    fn = cols(node("_iife", 268, 287, kind="function", lang="typescript"), 41, 1)
    inner = cols(node("create", 270, 280, kind="function", lang="typescript"), 2, 3)
    other = node("fromAjax", 295, 529, lang="typescript")
    fu = units.file_units([fn, var, inner, other], F)
    assert [u.name for u in fu.units] == ["ajax", "fromAjax"]
    assert fu.unit_of[fn["id"]] == fu.unit_of[inner["id"]] == var["id"]
    assert sum(u.lines for u in fu.units) == 20 + 235


def test_an_enum_written_on_one_line_holds_its_values() -> None:
    enum = cols(node("OSKind", 31, 31, kind="enum", lang="csharp"), 4, 60)
    values = [cols(node(f"OSKind.{v}", 31, 31, kind="field", lang="csharp"), 20 + 9 * i, 27 + 9 * i)
              for i, v in enumerate(("Unknown", "Windows", "Linux"))]
    rest = node("Detect", 40, 400, kind="class", lang="csharp")
    fu = units.file_units([*values, enum, rest], F)
    assert [u.name for u in fu.units] == ["OSKind", "Detect"]
    assert {fu.unit_of[v["id"]] for v in values} == {enum["id"]}


def test_two_fields_declared_on_one_line_stay_two_units() -> None:
    """Their columns do not nest: neither holds the other."""
    a = cols(node("T._cpu", 29, 29, kind="field", lang="csharp"), 20, 31)
    b = cols(node("T._os", 29, 29, kind="field", lang="csharp"), 33, 43)
    assert [u.name for u in units.file_units([a, b], F).units] == ["T._cpu", "T._os"]


def test_names_bound_by_one_statement_stay_two_units() -> None:
    """``_OPENERS, _CLOSERS = "([{<", ")]}>"`` (analyze/base.py): each name's
    span runs to the end of the statement, so the second lies within the
    first by columns. Neither holds the other: a name that holds a value
    holds no other such name."""
    first = cols(node("_OPENERS", 2400, 2400, kind="variable"), 0, 35)
    second = cols(node("_CLOSERS", 2400, 2400, kind="variable"), 10, 35)
    fu = units.file_units([first, second], F)
    assert sorted(u.name for u in fu.units) == ["_CLOSERS", "_OPENERS"]
    assert fu.unit_of[second["id"]] == second["id"]
    # a function assigned to one of two fields on a line is still that field's
    holder = cols(node("T.a", 8, 8, kind="field", lang="typescript"), 2, 40)
    callback = cols(node("_cb_map", 8, 8, lang="typescript"), 10, 39)
    assert [u.name for u in units.file_units([holder, callback], F).units] == ["T.a"]


def test_same_lines_without_columns_stay_two_units() -> None:
    """A survey with no columns cannot say which holds which."""
    a, b = node("a", 5, 9, kind="variable"), node("b", 5, 9)
    half = cols(node("c", 5, 9), 1, 2)
    assert len(units.file_units([a, b, half], F).units) == 3


# ---------------------------------------------------------------- dominant, over the lines in definitions


def test_a_member_that_dominates_the_members_but_not_the_file_is_not_named() -> None:
    """grpc ProtoToolsPlatform.cs: Execute, 31 of the 49 lines in definitions,
    was named under a threshold of 80% (the type's own 13 lines were left out
    of the total it was tested against)."""
    cls = jnode("T", 1, 49, kind="class", lang="csharp", path="T.cs")
    big = jnode("T.Execute", 10, 40, lang="csharp", path="T.cs")
    small = [jnode(f"T.p{i}", 42 + i, 42 + i, kind="property", lang="csharp", path="T.cs")
             for i in range(5)]
    d = report.build({"nodes": [cls, big, *small], "edges": []}, "T.cs")
    assert d["opened_types"] == ["T"] and d["dominant_unit"] is None
    assert "One definition, " not in text.render(d)


def test_a_definition_holding_eighty_percent_of_the_lines_in_definitions_is_named() -> None:
    cls = jnode("T", 1, 49, kind="class", lang="csharp", path="T.cs")
    big = jnode("T.Execute", 2, 46, lang="csharp", path="T.cs")
    small = [jnode(f"T.p{i}", 47 + i, 47 + i, kind="property", lang="csharp", path="T.cs")
             for i in range(2)]
    d = report.build({"nodes": [cls, big, *small], "edges": []}, "T.cs")
    assert d["dominant_unit"]["name"] == "T.Execute"
    assert d["dominant_unit"]["share"] >= d["settings"]["dominant_share"]


# ---------------------------------------------------------------- an orphan type goes with its members


def rust_type(methods_linked_to_type: bool = False) -> tuple[list[dict], list[dict], dict[str, Any]]:
    """A struct with no link of its own and two families of three methods."""
    holder = node("Engine", 1, 4, kind="struct", lang="rust", path="e.rs")
    fam = {k: [node(f"Engine::{k}{i}", s + i * 100, s + i * 100 + 99, kind="method", lang="rust",
                    path="e.rs") for i in range(n)]
           for k, s, n in (("a", 100, 3), ("b", 1000, 3))}
    edges = [edge(x, y) for ms in fam.values() for x in ms for y in ms if x is not y]
    edges += [edge(holder, m, "contains") for ms in fam.values() for m in ms]
    return [holder, *fam["a"], *fam["b"]], edges, {"holder": holder, **fam}


def test_a_type_with_no_link_is_placed_where_most_of_its_members_are() -> None:
    """just analyzer.rs read "Analyzer (unconnected): 7 of 7 members elsewhere:
    part-1 7" under the sentence about pub(super): nothing had been proposed
    for the struct. It goes with its methods, and is then apart from none."""
    nodes, edges, n = rust_type()
    extra = node("Engine::a3", 400, 499, kind="method", lang="rust", path="e.rs")
    edges += [edge(extra, n["a"][0]), edge(n["holder"], extra, "contains")]
    d = report.build({"nodes": [*nodes, extra], "edges": edges}, "e.rs")
    part_of = {u["id"]: p["id"] for p in d["parts"] for u in p["units"]}
    by = {u["id"]: u for p in d["parts"] for u in p["units"]}
    assert part_of[n["holder"]["id"]] == part_of[n["a"][0]["id"]] == "part-1"
    assert by[n["holder"]["id"]]["placed_by"] == "members"
    assert d["summary"]["placed_by_members"] == 1 and d["summary"]["placed_by_none"] == 0
    (one,) = d["types_apart"]["types"]
    assert (one["part"], one["members"], one["members_elsewhere"], one["elsewhere"]) == (
        "part-1", 7, 3, {"part-2": 3})
    assert "1 type with no link of its own is placed where most of its members are." in text.render(d)


def test_on_a_tie_the_earlier_part_takes_the_type() -> None:
    nodes, edges, n = rust_type()
    d = report.build({"nodes": nodes, "edges": edges}, "e.rs")
    part_of = {u["id"]: p["id"] for p in d["parts"] for u in p["units"]}
    assert part_of[n["holder"]["id"]] == "part-1"


def test_a_type_whose_members_are_not_placed_is_not_listed_apart() -> None:
    """Members with no link either: the type stays ``unconnected``, and a type
    that was not placed is apart from nothing."""
    nodes, edges, n = rust_type()
    edges = [e for e in edges if e["type"] == "contains"]
    d = report.build({"nodes": nodes, "edges": edges}, "e.rs")
    assert {p["id"] for p in d["parts"]} == {"unconnected"}
    assert d["types_apart"]["types"] == [] and d["summary"]["placed_by_members"] == 0
    assert "Types apart from their members" not in text.render(d)


def test_a_member_that_was_not_placed_is_not_elsewhere() -> None:
    """ripgrep defs.rs listed "File (facade): 9 of 9 members elsewhere:
    unconnected 9"."""
    nodes, edges, n = rust_type()
    loose = [node(f"Engine::z{i}", 2000 + i, 2000 + i, kind="method", lang="rust", path="e.rs")
             for i in range(4)]
    edges += [edge(n["holder"], m, "contains") for m in loose]
    edges = [e for e in edges if not (e["type"] == "calls" and "::b" in e["src"])]
    d = report.build({"nodes": [*nodes, *loose], "edges": edges}, "e.rs")
    part_of = {u["id"]: p["id"] for p in d["parts"] for u in p["units"]}
    assert part_of[loose[0]["id"]] == "unconnected" and part_of[n["holder"]["id"]] != "unconnected"
    assert d["types_apart"]["types"] == []


def test_a_type_goes_to_the_facade_when_its_members_stay_in_the_file() -> None:
    """Members in a group below the floor stay in the file (the facade): so
    does their type."""
    nodes, edges, n = rust_type()
    edges = [e for e in edges if not (e["type"] == "calls" and "::b" in e["src"])]
    small = [node(f"Engine::s{i}", 3000 + i * 5, 3004 + i * 5, kind="method", lang="rust", path="e.rs")
             for i in range(4)]
    edges = [e for e in edges if e["type"] == "contains"]
    edges += [edge(x, y) for x in small for y in small if x is not y]
    edges += [edge(n["holder"], m, "contains") for m in small]
    d = report.build({"nodes": [*nodes, *small], "edges": edges}, "e.rs")
    part_of = {u["id"]: p["id"] for p in d["parts"] for u in p["units"]}
    assert part_of[small[0]["id"]] == "facade" and part_of[n["holder"]["id"]] == "facade"


def _used_by_the_user_of(nodes: list[dict], target: dict, *units: dict) -> list[dict]:
    """Edges from one outside file into ``target`` and into each of ``units``:
    the units share that file with ``target``'s part and are placed there."""
    user = node("user", 1, 5, lang="rust", path="user.rs")
    nodes.append(user)
    return [edge(user, x) for x in (target, *units)]


def test_a_type_follows_members_the_outside_files_placed() -> None:
    """ripgrep sink.rs: SinkFinish had no link and its two methods none
    either; the methods went to part-1 by the outside files that use them
    and the struct stayed ``unconnected``, asked before they were placed."""
    nodes, edges, n = rust_type()
    sink = node("Sink", 2000, 2003, kind="struct", lang="rust", path="e.rs")
    methods = [node(f"Sink::m{i}", 2010 + i * 10, 2019 + i * 10, kind="method", lang="rust",
                    path="e.rs") for i in range(2)]
    edges += [edge(sink, m, "contains") for m in methods]
    edges += _used_by_the_user_of(nodes, n["b"][0], *methods)
    d = report.build({"nodes": [*nodes, sink, *methods], "edges": edges}, "e.rs")
    by = {u["id"]: (p["id"], u["placed_by"]) for p in d["parts"] for u in p["units"]}
    assert by[methods[0]["id"]] == by[methods[1]["id"]] == ("part-2", "fingerprint")
    assert by[sink["id"]] == ("part-2", "members")
    assert d["types_apart"]["types"] == [t for t in d["types_apart"]["types"] if t["name"] == "Engine"]


def test_members_the_outside_files_placed_count_toward_where_the_type_goes() -> None:
    """caddy httptransport.go: HTTPTransport sat in the facade with 5 of its
    methods while 8 were in part-1, four of them placed after it was."""
    nodes, edges, n = rust_type()                    # three members in each part: a tie
    more = [node(f"Engine::late{i}", 3000 + i * 10, 3009 + i * 10, kind="method", lang="rust",
                 path="e.rs") for i in range(2)]
    edges += [edge(n["holder"], m, "contains") for m in more]
    edges += _used_by_the_user_of(nodes, n["b"][0], *more)
    d = report.build({"nodes": [*nodes, *more], "edges": edges}, "e.rs")
    by = {u["id"]: (p["id"], u["placed_by"]) for p in d["parts"] for u in p["units"]}
    # (the type's first line makes its part the first one)
    assert by[n["holder"]["id"]] == (by[n["b"][0]["id"]][0], "members")
    assert by[n["holder"]["id"]][0] != by[n["a"][0]["id"]][0]


def test_a_type_inside_a_type_is_placed_before_the_one_that_holds_it() -> None:
    """The outer type is asked first (its id sorts first) and has no placed
    member yet; once the inner one is with its method, the outer follows."""
    nodes, edges, n = rust_type()
    outer = node("Outer", 5, 6, kind="struct", lang="rust", path="e.rs")
    inner = node("Outer::Inner", 7, 8, kind="struct", lang="rust", path="e.rs")
    method = node("Outer::Inner::run", 5000, 5099, kind="method", lang="rust", path="e.rs")
    assert outer["id"] < inner["id"]
    edges += [edge(outer, inner, "contains"), edge(inner, method, "contains"),
              edge(method, n["b"][0])]
    d = report.build({"nodes": [*nodes, outer, inner, method], "edges": edges}, "e.rs")
    by = {u["id"]: (p["id"], u["placed_by"]) for p in d["parts"] for u in p["units"]}
    assert by[inner["id"]] == by[outer["id"]] == (by[method["id"]][0], "members")


def test_a_type_whose_members_are_nowhere_goes_by_its_own_outside_files() -> None:
    nodes, edges, n = rust_type()
    lone = node("Lone", 2000, 2003, kind="struct", lang="rust", path="e.rs")
    member = node("Lone::m", 2010, 2019, kind="method", lang="rust", path="e.rs")
    edges += [edge(lone, member, "contains")]
    edges += _used_by_the_user_of(nodes, n["b"][0], lone)
    d = report.build({"nodes": [*nodes, lone, member], "edges": edges}, "e.rs")
    by = {u["id"]: (p["id"], u["placed_by"]) for p in d["parts"] for u in p["units"]}
    assert by[lone["id"]] == ("part-2", "fingerprint") and by[member["id"]] == ("unconnected", "none")


# ---------------------------------------------------------------- a call the survey ties elsewhere


def unbound(src: dict[str, Any], callee: str, line: int, meta: dict[str, Any] | None = None,
            module_path: str | None = None) -> dict[str, Any]:
    e = {"src": src["id"], "dst": f"x:external:0-0:{callee}:external_symbol", "type": "calls",
         "line": line, "is_resolved": False, "meta": {"callee_name": callee, **(meta or {})}}
    if module_path is not None:
        e["dst_ref"] = {"name": callee, "module_path": module_path}
    return e


def go_file() -> tuple[list[dict], dict[str, dict]]:
    n = {"New": node("New", 10, 20, lang="go", path="viper.go"),
         "caller": node("Viper.SafeWriteConfig", 100, 200, kind="method", lang="go", path="viper.go"),
         "debug": node("Viper.Debug", 300, 310, kind="method", lang="go", path="viper.go"),
         "expect": node("Parser.expect", 400, 420, kind="method", lang="go", path="viper.go")}
    return list(n.values()), n


@pytest.mark.parametrize(("callee", "meta", "module_path"), [
    ("New", {"qualifier": "errors"}, "errors"),                 # errors.New(...): viper.go line 1704
    ("New", {"qualifier": "slog"}, None),
    ("Debug", {}, "log/slog.Logger"),                           # v.logger.Debug(...)
    ("expect", {"receiver_type_hint": "Lexer"}, None),          # just parser.rs line 1562
    ("expect", {"receiver_type_hint": "std::result::Result<T, E>"}, None),
])
def test_a_call_the_survey_ties_to_another_module_or_type_names_no_definition_here(
        callee: str, meta: dict[str, Any], module_path: str | None) -> None:
    """Half of the calls listed on the third trial (651 of 1,268) carried such a
    field naming none of the candidates. They are counted, not listed, and not
    flagged as possibly crossing."""
    nodes, n = go_file()
    d = report.build({"nodes": nodes, "edges": [unbound(n["caller"], callee, 150, meta, module_path)]},
                     "viper.go")
    calls = d["unresolved_calls"]
    assert (calls["unresolved_calls"], calls["naming_a_definition_here"], calls["may_cross"]) == (1, 0, 0)
    assert calls["tied_elsewhere_by_the_survey"] == 1 and calls["calls"] == []
    assert d["summary"]["unresolved_tied_elsewhere"] == 1
    assert "1 more shares a name with a definition here" in text.render(d)


@pytest.mark.parametrize(("callee", "meta", "module_path", "candidate"), [
    ("expect", {"receiver_type_hint": "Parser"}, None, "expect"),          # the candidate's own type
    ("expect", {"receiver_type_hint": "crate::parse::Parser<'a>"}, None, "expect"),
    ("New", {"qualifier": "viper"}, None, "New"),                          # the file's own module
    ("New", {}, "github.com/spf13/viper", "New"),
    ("New", {"qualifier": "Self"}, None, "New"),                           # names no other module
    ("Debug", {"qualifier": "self"}, None, "debug"),
    ("New", {}, None, "New"),                                              # the survey says nothing
    ("New", {"stdlib_member_name": True}, None, "New"),                    # a shared name, not a target
])
def test_a_call_whose_hint_fits_a_candidate_or_says_nothing_is_still_listed(
        callee: str, meta: dict[str, Any], module_path: str | None, candidate: str) -> None:
    nodes, n = go_file()
    d = report.build({"nodes": nodes, "edges": [unbound(n["caller"], callee, 150, meta, module_path)]},
                     "viper.go")
    calls = d["unresolved_calls"]
    assert calls["tied_elsewhere_by_the_survey"] == 0
    assert [c["candidates"] for c in calls["calls"]] == [[n[candidate]["id"]]]


def test_a_hint_keeps_the_candidates_it_fits_and_drops_the_others() -> None:
    """Two definitions share the name; the receiver's type names one owner."""
    nodes, n = go_file()
    other = node("Lexer.expect", 500, 520, kind="method", lang="go", path="viper.go")
    d = report.build({"nodes": [*nodes, other], "edges": [
        unbound(n["caller"], "expect", 150, {"receiver_type_hint": "Lexer"})]}, "viper.go")
    (call,) = d["unresolved_calls"]["calls"]
    assert call["candidates"] == [other["id"]]


def test_a_method_inside_a_type_is_matched_by_its_own_owner() -> None:
    """The candidate is a unit (the class); the hint is read against the node
    that carries the name (its method)."""
    cls = node("Client", 1, 90, kind="class")
    method = node("Client.send", 10, 20, kind="method")
    caller = node("run", 100, 120)
    yes = report.build({"nodes": [cls, method, caller], "edges": [
        unbound(caller, "send", 105, {"receiver_type_hint": "Client"})]}, F)
    no = report.build({"nodes": [cls, method, caller], "edges": [
        unbound(caller, "send", 105, {"receiver_type_hint": "socket.socket"})]}, F)
    assert [c["candidates"] for c in yes["unresolved_calls"]["calls"]] == [[cls["id"]]]
    assert no["unresolved_calls"]["calls"] == [] and no["unresolved_calls"]["tied_elsewhere_by_the_survey"] == 1


# ---------------------------------------------------------------- an annotation is not a use


def two_halves(source_lines: dict[int, str], extra_edges: Any = (), kinds: str = "class",
               ) -> tuple[dict[str, Any], str, dict[str, dict]]:
    """Two cliques of three 100-line definitions (a* from line 1, b* from 1001),
    one call a1 -> b1, and a file text that is blank but for ``source_lines``."""
    n = {f"{p}{i}": node(f"{p}{i}", s + i * 100, s + i * 100 + 99, kind=kinds)
         for p, s in (("a", 1), ("b", 1001)) for i in range(3)}
    edges = [edge(n[f"{p}{i}"], n[f"{p}{j}"]) for p in "ab" for i in range(3) for j in range(3) if i != j]
    edges += [edge(n["a1"], n["b1"], line=150), *extra_edges(n)] if callable(extra_edges) else edges
    text_lines = [source_lines.get(i, "") for i in range(1, 1400)]
    return {"nodes": list(n.values()), "edges": edges}, "\n".join(text_lines), n


def test_under_the_future_import_an_annotation_is_no_load_time_link() -> None:
    """cxx_value_flow.py read load_failure on two links that were both
    ``name: tuple[Other, ...]`` in a class body, in a file whose line 83 is the
    future import: nothing evaluates either."""
    both = lambda n: [edge(n["a0"], n["b0"], "references", line=5),          # noqa: E731
                      edge(n["b0"], n["a0"], "references", line=1005)]
    lines = {5: "v: tuple[b0, ...] = ()", 1005: "w: list[a0]"}
    survey, source, n = two_halves({1: "from __future__ import annotations", **lines}, both)
    d = report.build(survey, F, source=source)
    (cycle,) = d["cycles"]
    assert cycle["consequence"] == "lazy_import_fixes"
    assert {link["binds_at"] for link in cycle["links"] if link["edge_type"] == "references"} == {"annotation"}
    assert d["annotations"] == {"deferred": True, "read_at_load_without_link": []}
    # the same file without the import: Python reads both while the classes are made
    survey, source, n = two_halves(lines, both)
    d = report.build(survey, F, source=source)
    assert d["cycles"][0]["consequence"] == "load_failure"


def test_without_the_import_a_signature_annotation_binds_at_load_whatever_its_source() -> None:
    """``def a0(x: b0)``: the edge leaves a function, which read as call time."""
    one = lambda n: [edge(n["a0"], n["b0"], "references", line=5)]            # noqa: E731
    survey, source, n = two_halves({5: "def a0(x: b0) -> None: ..."}, one, kinds="function")
    d = report.build(survey, F, source=source)
    (link,) = [c for c in d["cut_links"] if c["edge_type"] == "references"]
    assert link["binds_at"] == "load"


@pytest.mark.parametrize(("lines", "expected"), [
    ({5: "x: b0 = b0()"}, "call"),                              # also a value on that line: not only an annotation
    ({4: "def outer():", 5: "    y: b0 = 1"}, "annotation"),    # a local's annotation is never evaluated
    ({4: "def outer():", 5: "    def inner(z: b0): ..."}, "call"),   # read when outer runs
    ({4: "async def f(*a: b0, **k: b0) -> b0:", 5: "    return b0"}, "call"),
    ({5: "def broken(:"}, "call"),                              # the text does not parse: nothing is claimed
    ({5: 'x: "b0" = 1'}, "annotation"),                         # a quoted annotation is text: never evaluated
    ({5: 'x: list["b0"] = []'}, "annotation"),                  # the name is only inside the quotes
    ({5: 'x: "dict[str, b0]" = {}'}, "annotation"),
    ({5: 'def f(y: "b0", z: b0): ...'}, "load"),                # quoted and bare on one line: the bare one is read
    ({5: 'x: "not a name (" = b0'}, "call"),                    # quoted text that is no expression; b0 is a value
])
def test_when_an_annotation_binds(lines: dict[int, str], expected: str) -> None:
    one = lambda n: [edge(n["a0"], n["b0"], "references", line=5)]            # noqa: E731
    survey, source, n = two_halves(lines, one, kinds="function")
    d = report.build(survey, F, source=source)
    (link,) = [c for c in d["cut_links"] if c["edge_type"] == "references"]
    assert link["binds_at"] == expected


def test_a_signature_line_that_only_annotates_binds_at_load() -> None:
    one = lambda n: [edge(n["a0"], n["b0"], "references", line=4)]            # noqa: E731
    survey, source, n = two_halves({4: "async def f(p: int, /, *a: b0, k: int = 3, **kw: b0) -> b0:",
                                    5: "    return None"}, one, kinds="function")
    d = report.build(survey, F, source=source)
    (link,) = [c for c in d["cut_links"] if c["edge_type"] == "references"]
    assert link["binds_at"] == "load"


def test_another_language_and_a_file_not_read_are_left_as_they_were() -> None:
    one = lambda n: [edge(n["a0"], n["b0"], "references", line=5)]            # noqa: E731
    survey, source, n = two_halves({1: "from __future__ import annotations", 5: "v: b0"}, one)
    assert report.build(survey, F)["annotations"] is None                     # no text
    for x in survey["nodes"]:
        x["language"] = "go"
    d = report.build(survey, F, source=source)
    assert d["annotations"] is None and d["summary"]["annotations_at_load_crossing_without_link"] is None
    assert [c["binds_at"] for c in d["cut_links"] if c["edge_type"] == "references"] == ["load"]


def test_an_annotation_python_reads_at_load_with_no_link_is_listed() -> None:
    """mitmproxy http.py: ``class Response(Message)`` one way, and the other way
    ``data: MessageData`` and ``-> Headers`` in ``Message``, which the survey
    did not record. The cycle read lazy_import_fixes; it binds at load both
    ways. The command makes no link of them; it names them."""
    base = lambda n: [edge(n["b0"], n["a0"], "extends", line=1001)]           # noqa: E731
    survey, source, n = two_halves(
        {5: "data: b0", 6: "def headers(self) -> b1: ...", 7: "local: a2", 8: "x: nowhere"}, base,
        kinds="function")
    d = report.build(survey, F, source=source)
    assert d["cycles"][0]["consequence"] == "lazy_import_fixes"
    listed = d["annotations"]["read_at_load_without_link"]
    # line 7 names a2, which a0 already links to; line 8 names nothing of the file
    assert [(u["line"], u["name"], u["crosses"]) for u in listed] == [
        (5, "b0", True), (6, "b1", True)]
    assert listed[0]["unit"] == n["a0"]["id"] and listed[0]["names_unit"] == n["b0"]["id"]
    assert d["summary"]["annotations_at_load_crossing_without_link"] == 2
    said = text.render(d)
    assert "2 annotations name a definition in another part with no link recorded" in said
    assert "line 5, b0 (part-1 -> part-2); line 6, b1 (part-1 -> part-2)." in said
    # with a link beside it, or under the future import, nothing is listed
    linked = lambda n: [*base(n), edge(n["a0"], n["b0"], "references", line=5)]   # noqa: E731
    survey, source, n = two_halves({5: "data: b0"}, linked, kinds="function")
    assert report.build(survey, F, source=source)["annotations"]["read_at_load_without_link"] == []
    survey, source, n = two_halves({1: "from __future__ import annotations", 5: "data: b0"}, base)
    d = report.build(survey, F, source=source)
    assert d["annotations"]["read_at_load_without_link"] == []
    assert "name a definition in another part with no link recorded" not in text.render(d)


def test_more_annotations_than_are_shown_end_in_an_ellipsis() -> None:
    base = lambda n: [edge(n["b0"], n["a0"], "extends", line=1001)]           # noqa: E731
    survey, source, n = two_halves(dict.fromkeys(range(5, 15), "v: b0") | {700: "orphan: b0"}, base)
    said = text.render(report.build(survey, F, source=source))
    assert "10 annotations name" in said and "; ...." in said


# ---------------------------------------------------------------- what the survey says of itself


def test_a_partly_parsed_file_is_said_to_be_one() -> None:
    """libzmq socket_base.cpp: 22 damaged nodes, bind and connect_internal (611
    lines) in no unit, and the report said nothing of it."""
    survey, source, n = two_halves({})
    reason = "partial_parse: 22 damaged node(s); declarations in or after the damaged region may be missing"
    survey["limits"] = {"failed_files": [{"analyzer": "cpp", "path": "other.cpp", "reason": "x"},
                                         {"analyzer": "cpp", "path": F, "reason": reason}, "noise"]}
    d = report.build(survey, F)
    assert d["parse"] == {"complete": False, "reason": reason} and d["summary"]["partly_parsed"] is True
    assert f"The survey read this file only in part ({reason}): definitions may be missing" in text.render(d)
    survey["limits"] = {"failed_files": [{"path": F}]}
    assert "(no reason given)" in text.render(report.build(survey, F))


def test_a_file_read_whole_and_a_survey_that_does_not_say() -> None:
    survey, source, n = two_halves({})
    survey["limits"] = {"failed_files": []}
    d = report.build(survey, F)
    assert d["parse"] == {"complete": True, "reason": None} and d["summary"]["partly_parsed"] is False
    assert "only in part" not in text.render(d)
    for limits in ({}, {"failed_files": None}, None):
        survey["limits"] = limits
        d = report.build(survey, F)
        assert d["parse"] is None and d["summary"]["partly_parsed"] is None


@pytest.mark.parametrize(("extra", "facts", "line"), [
    ({"generated_at": "2026-12-23T21:58:38.978634Z", "limits": {"analyzer_version": "hypergumbo-11.5.2"},
      "analysis_runs": [{"pass": "python"}, {"pass": "scip_python"}, {"pass": "scip_typescript"}, "x"]},
     {"generated_at": "2026-12-23T21:58:38.978634Z", "analyzer_version": "hypergumbo-11.5.2",
      "backends": ["scip_python", "scip_typescript"]},
     "Survey: made 2026-12-23 21:58 UTC, by hypergumbo-11.5.2, with the backends scip_python, scip_typescript."),
    ({"generated_at": "yesterday", "analysis_runs": [{"pass": "python"}]},
     {"generated_at": "yesterday", "analyzer_version": None, "backends": []},
     "Survey: made yesterday, with no backend beside the tree-sitter analyzers."),
    ({"limits": {"analyzer_version": "v9"}},
     {"generated_at": None, "analyzer_version": "v9", "backends": None},
     "Survey: by v9, its backends are not recorded."),
    ({}, {"generated_at": None, "analyzer_version": None, "backends": None},
     "Survey: its date and backends are not recorded in it."),
])
def test_the_report_names_the_survey_it_read(extra: dict[str, Any], facts: dict[str, Any], line: str) -> None:
    """The backend set changes the proposal: the same grouping on 14 of this
    repository's 52 files between the default backends and tree-sitter alone."""
    survey, source, n = two_halves({})
    d = report.build({**survey, **extra}, F)
    assert d["survey"] == facts
    assert line + "\n" in text.render(d)


def test_the_backend_names_are_the_ones_the_cache_key_resolves() -> None:
    """report reads BACKEND_NAMES; resolved_backend_set appends each name as a
    literal. One that is added there and not here would read as "no backend"."""
    import inspect
    import re

    from hypergumbo_core import backend_selection

    appended = re.findall(r'names\.append\("(\w+)"\)',
                          inspect.getsource(backend_selection.resolved_backend_set))
    assert sorted(appended) == sorted(backend_selection.BACKEND_NAMES) and len(appended) == 4


# ---------------------------------------------------------------- the words of the report


def test_every_definition_is_named_with_its_first_line() -> None:
    """Overloads share a name and a callback carries one the analyzer made up
    (``_cb_describe``): the line is what a reader can go to."""
    from test_split_suggest import two_features

    nodes, edges = two_features()
    crossing = {"src": nodes[0]["id"], "dst": "x", "type": "calls", "line": 7, "is_resolved": False,
                "meta": {"callee_name": "b0"}}
    said = text.render(report.build({"nodes": nodes, "edges": [*edges, crossing]}, F))
    assert "a0:1, a1:101, a2:201" in said
    assert "  - line 7 in a0:1 (part-1): b0 shares its name with b0:1001 (part-2)" in said
    assert "   3 definitions " in said and " units" not in said
    assert "1 call from this file not bound to a definition; 1 names a definition here" in said
    assert "  at load time: " not in said                      # no cycle: the words are not used


def test_a_candidate_that_holds_the_named_definition_is_said_to_hold_it() -> None:
    """A reader: "encode shares its name with Message:233. Message is not
    called encode; I guess it has such a method"."""
    from test_split_suggest import two_features

    nodes, edges = two_features()
    holder = node("Message", 1001, 1100, kind="class")
    nodes[3] = holder
    method = node("Message.encode", 1010, 1020, kind="method")
    edges = [e for e in edges if "b0" not in e["src"] + e["dst"]]
    edges += [edge(holder, nodes[4]), edge(nodes[4], holder)]
    crossing = {"src": nodes[0]["id"], "dst": "x", "type": "calls", "line": 7, "is_resolved": False,
                "meta": {"callee_name": "encode"}}
    said = text.render(report.build({"nodes": [*nodes, method], "edges": [*edges, crossing]}, F))
    assert "encode shares its name with a definition in Message:1001 (part-2)" in said


def test_the_rust_sentence_tells_a_sibling_module_from_a_child() -> None:
    """A reader: "child modules already see private fields"."""
    assert text.MEMBER_COST["wider_field_visibility"] == (
        "In Rust a method in a sibling module reaches its type's private fields only if they "
        "are made pub(super) or wider; in a child module of the type's own it needs nothing.")


def test_the_report_ends_with_the_words_it_used() -> None:
    """Three readers given a report and the help text could define none of
    facade, base, unconnected and modularity. Only the roles listed are
    explained."""
    nodes, edges, n = one_class()
    said = text.render(report.build({"nodes": nodes, "edges": edges}, J))
    legend = said[said.index("How to read this"):]
    assert "  part: definitions that would move together." in legend
    assert ("  facade: what stays at the file's path: code that uses 3 or more of the groups "
            "the links fall into") in legend
    assert "  definition: a function, type, method or variable" in legend
    assert "  opened: a type that holds most of the file is not one definition here" in legend
    # every definition is in one of the counts of the sentence on placement
    s = report.build({"nodes": nodes, "edges": edges}, J)["summary"]
    assert "; an opened type's own declaration, which stays: 1." in said
    assert s["units"] == (s["placed_by_same_file_links"] + s["placed_by_fingerprint"]
                          + s["placed_by_none"] + s["placed_by_below_floor"]
                          + s["placed_by_members"] + s["placed_by_opened_type"])
    assert "  modularity: " in legend and "  outside files: " in legend
    assert "  base: " not in legend and "  unconnected: " not in legend
    assert "Costliest to move (outside the facade)\n" in said
    lone = text.render(report.build({"nodes": [node("a", 1, 5)], "edges": []}, F))
    assert "  unconnected: no link to other code of the file" in lone and "  facade: " not in lone


def test_the_legend_explains_a_base_when_there_is_one() -> None:
    from test_split_suggest import clique

    groups = [clique(f"f{g}", 1 + g * 1000) for g in range(4)]
    util = node("util", 5000, 5005)
    nodes = [x for ns, _ in groups for x in ns] + [util]
    edges = [e for _, es in groups for e in es] + [edge(ns[0], util) for ns, _ in groups]
    said = text.render(report.build({"nodes": nodes, "edges": edges}, F))
    assert "  base: code that 3 or more of those groups use, with what it uses." in said
    assert "  opened: " not in said and "  at load time: " not in said


def test_a_cycles_parts_are_listed_in_number_order() -> None:
    """Thirteen parts in a ring read "part-1 <-> part-10 <-> part-11 <-> ...
    <-> part-2", in the order of their text, with arrows that showed no
    adjacency."""
    assert text._in_number_order(["part-10", "facade", "part-2", "base", "part-1"]) == [
        "part-1", "part-2", "part-10", "base", "facade"]


def test_the_first_line_of_a_same_named_definition_is_no_mention() -> None:
    """viper.go: the one "mention" of the function OnConfigChange was the
    declaration of the method Viper.OnConfigChange."""
    fn = node("OnConfigChange", 10, 12, lang="go", path="viper.go")
    method = node("Viper.OnConfigChange", 20, 25, kind="method", lang="go", path="viper.go")
    lines = [""] * 40
    lines[9] = "func OnConfigChange(run func()) { v.OnConfigChange(run) }"
    lines[19] = "func (v *Viper) OnConfigChange(run func()) {"
    d = report.build({"nodes": [fn, method], "edges": []}, "viper.go", source="\n".join(lines))
    assert d["not_seen"]["units"] == []
    lines[29] = "OnConfigChange(nil)"
    d = report.build({"nodes": [fn, method], "edges": []}, "viper.go", source="\n".join(lines))
    assert {u["name"]: u["lines"] for u in d["not_seen"]["units"]} == {
        "OnConfigChange": [30], "Viper.OnConfigChange": [30]}


@pytest.mark.parametrize(("lang", "words"), [
    ("python", "a name used only in an annotation is not always an edge"),
    ("c", "a global variable has a node only when it is a table that holds functions"),
    ("javascript", "a cycle's cost is given for ES modules: in a CommonJS file (require, "
                   "module.exports)"),
])
def test_the_limits_say_what_the_trial_found_missing(lang: str, words: str) -> None:
    said = text.render(report.build({"nodes": [node("a", 1, 5, lang=lang)], "edges": []}, F, source="a\n"))
    assert f"Analyzer limit: {words}" in said
