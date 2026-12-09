# SPDX-License-Identifier: AGPL-3.0-or-later
"""The C# analyzer binds a call itself only when ONE overload is left
(ADR-0064 ruling 4, INV-jutog; WI-tosut).

Of its own file's overloads the analyzer keeps the ones the argument count
and the written type arguments leave. One left: it binds it (``own_type``,
``receiver_type``). Several: the arguments' types decide, and only the
shared pass judges them, so the call is handed over with its facts and the
pass binds the one the types leave, or leaves a tie unresolved with its
candidates. Before, the analyzer kept the last declared. A call left among
overloads that all declare one return type still types its result.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.ir import Edge
from hypergumbo_lang_mainstream.csharp import analyze_csharp

_SVC = (
    "class Svc {\n"
    "  void Put(string key) {}\n"          # 2
    "  void Put(int key) {}\n"             # 3
    "  void Only(int key) {}\n"            # 4
    "  Svc Make(int x) => null;\n"         # 5
    "  Svc Make(string x) => null;\n"      # 6
    "  Svc Mixed(int x) => null;\n"        # 7
    "  Other Mixed(string x) => null;\n"   # 8
    "  void Run(object o, Svc s) {\n"      # 9
    "    Put(o);\n"                        # 10
    "    Only(1);\n"                       # 11
    "    s.Put(o);\n"                      # 12
    "    s.Only(2);\n"                     # 13
    "    Make(o).Chained();\n"             # 14
    "    Mixed(o).Lost();\n"               # 15
    "    var made = Make(o); made.Later();\n"  # 16
    "    var other = s.Make(o); other.After();\n"  # 17
    "  }\n"
    "}\n"
)


def _edges(tmp_path: Path) -> tuple[list[Edge], dict[str, int]]:
    (tmp_path / "Svc.cs").write_text(_SVC)
    result = analyze_csharp(tmp_path)
    run = next(s.id for s in result.symbols if s.name == "Svc.Run")
    lines = {s.id: s.span.start_line for s in result.symbols if s.span}
    return [e for e in result.edges if e.src == run and e.edge_type == "calls"], lines


def test_several_overloads_left_are_handed_over_with_their_facts(tmp_path: Path) -> None:
    edges, lines = _edges(tmp_path)
    resolved = sorted((e.line, lines[e.dst]) for e in edges if e.is_resolved)
    # Control: one overload left is bound here (Only, by the count).
    assert resolved == [(11, 4), (13, 4)]
    stubs = {e.line: e.meta or {} for e in edges if not e.is_resolved
             and (e.meta or {}).get("callee_name") == "Put"}
    assert stubs[10]["enclosing_class"] == "Svc"
    assert stubs[12]["receiver_type_hint"] == "Svc"
    assert stubs[10]["arguments"] == stubs[12]["arguments"] == [{"type": "object"}]


def test_a_tie_of_one_return_type_still_types_the_result(tmp_path: Path) -> None:
    edges, _ = _edges(tmp_path)
    hints = {(e.meta or {}).get("callee_name"): (e.meta or {}).get("receiver_type_hint")
             for e in edges if not e.is_resolved}
    assert hints["Chained"] == "Svc"
    assert hints["Later"] == hints["After"] == "Svc"
    # Control: overloads of two return types type nothing.
    assert hints["Lost"] is None


def test_end_to_end_the_shared_pass_decides_a_tie_the_analyzer_handed_over(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "Svc.cs").write_text(
        "class Svc {\n"
        "  void Put(string key) {}\n"
        "  void Put(int key) {}\n"
        "  void Run(object o) {\n"
        "    Put(1);\n"
        "    this.Put(\"k\");\n"
        "    Put(o);\n"
        "  }\n"
        "}\n"
    )
    out = tmp_path / "map.json"
    run_behavior_map(root, out)
    data: dict[str, Any] = json.loads(out.read_text())
    nodes = {n["id"]: n for n in data["nodes"]}
    run = next(n["id"] for n in data["nodes"] if n["name"] == "Svc.Run")
    reached = sorted(
        (line, nodes[e["dst"]]["span"]["start_line"])
        for e in data["edges"] if e["src"] == run and e["type"] == "calls"
        and e.get("is_resolved", True)
        for line in (e.get("meta") or {}).get("call_lines") or [e["line"]]
    )
    assert reached == [(5, 3), (6, 2)]
    # The three sites fold into one stub; the third's is the tie.
    (stub,) = [e for e in data["edges"] if e["src"] == run and not e.get("is_resolved", True)]
    (tied,) = [c for c in stub["meta"]["candidates_values"] if c]
    assert sorted(nodes[c]["span"]["start_line"] for c in tied) == [2, 3]


_WIDGET = (
    "class Widget {\n"
    "  Widget(int a) {}\n"                        # 2
    "  Widget(string a) {}\n"                     # 3
    "  Widget(int a, int b = 0) {}\n"             # 4
    "  Widget(params object[] rest) {}\n"         # 5
    "}\n"
    "class App {\n"
    "  void Run(object o) {\n"
    "    new Widget(o);\n"                        # 9
    "    new Widget(1, 2);\n"                     # 10
    "    new Widget(1, 2, 3);\n"                  # 11
    "    new Widget();\n"                         # 12
    "  }\n"
    "}\n"
)


def test_a_constructor_is_chosen_from_its_declared_parameters(tmp_path: Path) -> None:
    """``best_by_arity`` over each constructor's ``meta["parameters"]``: a
    default and ``params`` are counted, as C# counts them; the rendered
    signature is not read (ADR-0058)."""
    (tmp_path / "W.cs").write_text(_WIDGET)
    result = analyze_csharp(tmp_path)
    lines = {s.id: s.span.start_line for s in result.symbols if s.span}
    bound = {e.line: lines[e.dst] for e in result.edges
             if e.edge_type == "calls" and e.is_resolved
             and (e.meta or {}).get("call_construct") == "constructor"}
    # Two arguments: (int, int = 0) takes them with no default substituted.
    # Three, or none: only the params constructor takes them.
    assert bound == {10: 4, 11: 5, 12: 5}
    # Each construction's ``instantiates`` edge is to the class.
    built = {e.line: lines[e.dst] for e in result.edges
             if e.edge_type == "instantiates" and e.is_resolved}
    assert built == {10: 1, 11: 1, 12: 1}


def test_a_constructor_tie_is_handed_over_with_its_candidates(tmp_path: Path) -> None:
    (tmp_path / "W.cs").write_text(_WIDGET)
    result = analyze_csharp(tmp_path)
    lines = {s.id: s.span.start_line for s in result.symbols if s.span}
    (stub,) = [e for e in result.edges if e.edge_type == "instantiates" and not e.is_resolved]
    meta = stub.meta or {}
    assert stub.line == 9 and meta["arguments"] == [{"type": "object"}]
    assert sorted(lines[c] for c in meta["candidates"]) == [2, 3]


def test_a_construction_takes_the_constructor_of_the_type_of_its_arity(tmp_path: Path) -> None:
    """``Box(int)`` and ``Box<T>(int)`` share the name ``Box.Box``; the type
    arguments ``new`` writes say which type it builds."""
    (tmp_path / "Box.cs").write_text(
        "namespace N {\n"
        "class Box { Box(int a) {} }\n"                 # 2
        "class Box<T> { Box(int a) {} }\n"              # 3
        "class Pair<A, B> { Pair(int a) {} }\n"         # 4
        "class Pair<A> { Pair(int a) {} }\n"            # 5
        "class App { void Run() {\n"
        "  new Box(1);\n"                               # 7
        "  new Box<string>(2);\n"                       # 8
        "  new N.Box<int>(3);\n"                        # 9
        "  new Pair<int, int>(4);\n"                    # 10
        "  new Pair<int, int, int>(5);\n"               # 11
        "} }\n"
        "}\n"
    )
    result = analyze_csharp(tmp_path)
    lines = {s.id: s.span.start_line for s in result.symbols if s.span}
    bound = {e.line: lines[e.dst] for e in result.edges
             if e.edge_type == "instantiates" and e.is_resolved}
    # ``new N.Box<int>(3)`` names its type through the namespace: a stub the
    # linkers bind, as before.
    assert bound == {7: 2, 8: 3, 10: 4}
    # Control: an arity no type of the name takes keeps both, a tie.
    (stub,) = [e for e in result.edges if e.edge_type == "instantiates"
               and not e.is_resolved and (e.meta or {}).get("candidates")]
    assert stub.line == 11 and sorted(lines[c] for c in (stub.meta or {})["candidates"]) == [4, 5]
