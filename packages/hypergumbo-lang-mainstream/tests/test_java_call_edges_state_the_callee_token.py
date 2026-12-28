# SPDX-License-Identifier: AGPL-3.0-or-later
"""``meta["callee_token"]``: where a Java call's callee NAME is written.

The Java analyzer stamps each ``calls`` edge of a method call with
``[line, column]`` of the method's name (line 1-indexed, column in UTF-8 bytes
from the start of the line). ``Edge.line`` is where the call EXPRESSION
starts: a call on a receiver starts where the receiver starts, so every call
of a chain written over several lines has the chain's first line. Only the
token tells the calls of the chain apart by position, and it is the position a
semantic backend's index records.

A construction (``new T()``, ``T::new``) is an ``instantiates`` edge and a
method reference (``this::m``) a ``references`` edge: neither is stamped.

Every expected column is read back from the source text: the bytes at the
token are the callee's name.
"""
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/java.py
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.ir import Edge, deduplicate_edges
from hypergumbo_lang_mainstream.java import (
    PASS_ID, _get_java_parser, _stamp_callee_token, analyze_java,
)


def _edges(tmp_path: Path, source: str) -> list[Edge]:
    (tmp_path / "A.java").write_text(source, encoding="utf-8")
    return analyze_java(tmp_path).edges


def _name(edge: Edge) -> str:
    """The callee's short name: of ``A.helper`` (a bound call) ``helper``."""
    return edge.dst.split(":")[-2].rpartition(".")[2]


def _calls(tmp_path: Path, source: str) -> list[tuple[int, str, int]]:
    """``(Edge.line, callee name, token line)`` of every ``calls`` edge, in
    token order; each token is checked to be the name in the source text."""
    lines = source.encode("utf-8").split(b"\n")
    found = []
    for edge in _edges(tmp_path, source):
        if edge.edge_type != "calls":
            continue
        name = _name(edge)
        line, column = (edge.meta or {})["callee_token"]
        written = name.encode("utf-8")
        assert lines[line - 1][column:column + len(written)] == written, (name, line, column)
        found.append((line, column, edge.line, name))
    return [(start, name, line) for line, _column, start, name in sorted(found)]


def test_each_call_of_a_chain_states_its_own_token(tmp_path: Path) -> None:
    """``Edge.line`` stays the line the chain starts on. The first stub has a
    typed receiver, the others state where theirs came from or nothing."""
    source = (
        "class A {\n  String run(StringBuilder b) {\n    return b.append(\"a\")\n"
        "        .append(\"b\")\n        .toString();\n  }\n}\n"
    )
    assert _calls(tmp_path, source) == [(3, "append", 3), (3, "append", 4), (3, "toString", 5)]


def test_the_stamp_is_added_to_the_stubs_own_facts(tmp_path: Path) -> None:
    source = "class A {\n  void run(StringBuilder b) {\n    b\n      .append(1);\n  }\n}\n"
    (edge,) = [e for e in _edges(tmp_path, source) if e.edge_type == "calls"]
    meta = edge.meta or {}
    assert meta["callee_token"] == [4, 7]
    assert (meta["receiver_type_hint"], meta["argument_count"]) == ("StringBuilder", 1)


@pytest.mark.parametrize("call", ["first(1)", "first(\n    1,\n    2)", "b.first(\n    1)"])
def test_a_name_on_the_first_line_is_on_the_edges_line(tmp_path: Path, call: str) -> None:
    source = f"class A {{\n  void run(B b) {{\n    {call};\n  }}\n}}\n"
    assert _calls(tmp_path, source) == [(3, "first", 3)]


def test_the_column_counts_bytes(tmp_path: Path) -> None:
    source = "class A {\n  void run(B b) {\n    String s = \"é😀\" + b.load();\n  }\n}\n"
    assert _calls(tmp_path, source) == [(3, "load", 3)]
    (edge,) = [e for e in _edges(tmp_path, source) if e.edge_type == "calls"]
    # Two characters of 2 and 4 bytes: 4 more than the character column.
    assert (edge.meta or {})["callee_token"] == [3, source.split("\n")[2].index("load") + 4]


def test_a_call_bound_to_the_enclosing_types_member(tmp_path: Path) -> None:
    """The resolved branch: a bare call and one on ``this``."""
    source = (
        "class A {\n  void helper() {}\n  void run() {\n    helper();\n"
        "    this\n      .helper();\n  }\n}\n"
    )
    assert _calls(tmp_path, source) == [(4, "helper", 4), (5, "helper", 6)]
    assert all(e.is_resolved for e in _edges(tmp_path, source) if e.edge_type == "calls")


def test_the_other_receivers_an_unresolved_call_is_written_on(tmp_path: Path) -> None:
    """An imported type, a qualified type, explicit type arguments, ``super``,
    a standard stream (whose stub's meta is rebuilt before the stamp)."""
    source = (
        "import java.nio.file.Files;\nclass A {\n  void run(B b) {\n"
        "    Files\n      .createTempFile(null, null);\n"
        "    java.nio.file\n      .Files\n      .size(null);\n"
        "    b\n      .<String>\n      pick();\n"
        "    super\n      .close();\n"
        "    System.out\n      .println(1);\n  }\n}\n"
    )
    assert _calls(tmp_path, source) == [
        (4, "createTempFile", 5), (6, "size", 8), (9, "pick", 11), (12, "close", 13),
        (14, "println", 15),
    ]


def test_a_construction_and_a_method_reference_are_not_stamped(tmp_path: Path) -> None:
    source = (
        "class A {\n  void go() {}\n  void run() {\n    Object o = new Box();\n"
        "    Runnable r = this::go;\n    Object f = (F) Box::new;\n  }\n}\n"
    )
    edges = _edges(tmp_path, source)
    assert sorted(e.edge_type for e in edges) == ["instantiates", "instantiates", "references"]
    assert not any("callee_token" in (e.meta or {}) for e in edges)


def test_two_sites_of_one_relationship_keep_both_tokens(tmp_path: Path) -> None:
    """Per call site: the collapse into one edge lists each site's token."""
    source = (
        "class A {\n  void helper() {}\n  void run() {\n    helper();\n    helper();\n  }\n}\n"
    )
    (edge,) = deduplicate_edges(
        [e for e in _edges(tmp_path, source) if e.edge_type == "calls"])
    assert sorted((edge.meta or {})["callee_token_values"]) == [[4, 4], [5, 4]]


def test_only_a_new_calls_edge_the_token_names_is_stamped() -> None:
    """The stamping rule itself: not an edge of an earlier call site, not an
    edge that reaches a callee of another name, not another edge type; and the
    meta dict an edge came with is not written to."""
    parser = _get_java_parser()
    assert parser is not None
    source = b"class A { int x = b.load(); }"
    nodes = [parser.parse(source).root_node]
    while nodes[-1].type != "method_invocation":
        nodes.extend(nodes.pop().children)
    shared = {"argument_count": 0}

    def edge(name: str, edge_type: str = "calls") -> Edge:
        return Edge.create(
            src="java:A.java:1-1:A:class", dst=f"java:A.java:1-1:{name}:method",
            edge_type=edge_type, line=1, evidence_type="ast_call_direct", meta=shared,
            origin=PASS_ID, origin_run_id="run",
        )

    edges = [edge("B.load"), edge("B.load"), edge("B.save"), edge("B.load", "references")]
    _stamp_callee_token(edges, 1, nodes[-1], source)
    assert [(e.meta or {}).get("callee_token") for e in edges] == [None, [1, 20], None, None]
    assert shared == {"argument_count": 0}
