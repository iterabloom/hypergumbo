# SPDX-License-Identifier: AGPL-3.0-or-later
"""``meta["callee_token"]``: where a call's callee NAME is written (WI-figag).

The JavaScript / TypeScript analyzer stamps each ``calls`` edge of a call
expression with ``[line, column]`` of the token that names the callee (line
1-indexed, column in UTF-8 bytes). ``Edge.line`` is where the call
EXPRESSION starts; for a call written over several lines the token is
elsewhere, and only the token is what a semantic backend's index records.
Expectations are written from the source below.
"""
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/js_ts.py
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.ir import deduplicate_edges
from hypergumbo_lang_mainstream.js_ts import analyze_javascript

_SOURCE = """\
function helper(v) { return v; }
function run(store, f) {
  helper(1);
  store
    .load("k");
  this.foo.foo();
  obj['m']();
  f.call(null);
  const s = "é😀" + store.save(2);
  helper(2);
}
function alias() {
  const h = helper;
  h(3);
}
(() => 1)();
"""


def _calls(tmp_path: Path) -> dict[str, list]:
    (tmp_path / "a.js").write_text(_SOURCE, encoding="utf-8")
    result = analyze_javascript(tmp_path)
    out: dict[str, list] = {}
    for edge in result.edges:
        if edge.edge_type != "calls":
            continue
        name = (edge.meta or {}).get("callee_name") or edge.dst.split(":")[-2]
        out.setdefault(name, []).append(edge)
    return out


def test_the_reach_every_call_of_the_source_is_an_edge(tmp_path: Path) -> None:
    calls = _calls(tmp_path)
    assert {"helper", "load", "foo", "save"} <= set(calls)


def test_a_bare_call_names_its_identifier(tmp_path: Path) -> None:
    first, second, _alias = _calls(tmp_path)["helper"]
    assert (first.meta["callee_token"], second.meta["callee_token"]) == ([3, 2], [10, 2])


def test_two_sites_of_one_relationship_keep_both_tokens(tmp_path: Path) -> None:
    """Per call site: the collapse into one edge lists each site's token."""
    (edge,) = deduplicate_edges(
        [edge for edge in _calls(tmp_path)["helper"] if edge.src.endswith(":run:function")])
    assert edge.meta["callee_token_values"] == [[10, 2], [3, 2]]
    assert "callee_token" not in edge.meta and edge.meta["call_lines"] == [3, 10]


def test_a_call_over_two_lines_names_the_property_on_its_own_line(tmp_path: Path) -> None:
    (edge,) = _calls(tmp_path)["load"]
    assert edge.line == 4
    assert edge.meta["callee_token"] == [5, 5]


def test_the_callee_of_a_chained_member_is_the_last_property(tmp_path: Path) -> None:
    (edge,) = _calls(tmp_path)["foo"]
    assert edge.meta["callee_token"] == [6, 11]


def test_the_column_counts_bytes(tmp_path: Path) -> None:
    """``"é😀"`` is 2 characters, 3 UTF-16 code units and 6 bytes."""
    (edge,) = _calls(tmp_path)["save"]
    line = _SOURCE.splitlines()[8]
    assert edge.meta["callee_token"] == [9, len(line[: line.index("save")].encode("utf-8"))]
    assert edge.meta["callee_token"][1] == line.index("save") + 4


def test_an_edge_whose_callee_the_token_does_not_name_is_not_stamped(tmp_path: Path) -> None:
    """``const h = helper; h(3)`` is a call of ``helper`` through the token
    ``h``: that position names ``h``, not ``helper``. The control beside it:
    ``f.call(null)`` names ``call`` and its edge says ``call``."""
    edges = _calls(tmp_path)["helper"]
    (through_h,) = [edge for edge in edges if edge.line == 14]
    assert "callee_token" not in (through_h.meta or {})
    (call,) = _calls(tmp_path)["call"]
    assert call.meta["callee_token"] == [8, 4]


def test_a_computed_member_writes_no_token(tmp_path: Path) -> None:
    (edge,) = _calls(tmp_path)["m"]
    assert edge.line == 7 and "callee_token" not in (edge.meta or {})


def test_a_callee_that_is_not_a_name_writes_no_token(tmp_path: Path) -> None:
    """``(() => 1)()``: the edge to the function the call runs has no name token."""
    (iife,) = [
        edge for edges in _calls(tmp_path).values() for edge in edges if edge.line == 16]
    assert "callee_token" not in (iife.meta or {})


_TYPE_ARGUMENTS = """\
import axios from 'axios';
import { get } from './get';
const c = new Client();
async function load(a: number) {
  await c.plain<Order>(1);
  return await axios.get<Order>('/orders');
}
async function others(a: number) {
  await get<Order>(1);
  if (!c.negated<Order>(1)) return a + c.added<Order>(1);
  (await c.parenthesised)<Order>(1);
  (await axios.defaults).adapter;
  await axios.defaults.get<Order>(1);
}
"""


def test_an_operator_before_a_call_with_type_arguments_is_not_its_callee(tmp_path: Path) -> None:
    """The grammar reads ``await c.plain<T>(1)`` as a call of ``await c.plain``.
    The call is the one ``c.plain<T>(1)`` is, and no attribute read. The control:
    a callee in parentheses is awaited itself, and names nothing."""
    (tmp_path / "a.ts").write_text(_TYPE_ARGUMENTS)
    edges = [edge for edge in analyze_javascript(tmp_path).edges if "a.ts:" in edge.src]
    calls = {
        (edge.dst.split(":")[-2], edge.line): edge for edge in edges
        if edge.edge_type == "calls" and "callee_token" in (edge.meta or {})
    }
    assert {site: edge.meta["callee_token"] for site, edge in calls.items()} == {
        ("plain", 5): [5, 10], ("get", 6): [6, 21], ("get", 9): [9, 8],
        ("negated", 10): [10, 9], ("added", 10): [10, 41], ("get", 13): [13, 23]}
    reads = {
        (edge.dst.split(":")[-2], edge.line): (edge.meta or {}).get("attr_carrier")
        for edge in edges if edge.edge_type == "module_attr_ref"}
    assert reads == {
        ("axios.defaults", 12): None,
        ("axios.defaults", 13): "axios.defaults.get<Order>@13"}
