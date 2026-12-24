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
