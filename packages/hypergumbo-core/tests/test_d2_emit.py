# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the D2 emitter.

The emitter is checked on properties a D2 parser and a reader both rely on:
every label is one safely quoted string, every edge names keys that were
declared, every marking has a cue that is not colour alone, and the caption
carries the view's population and legend. The output is not rendered here
(no ``d2`` binary in the test environment).
"""
from __future__ import annotations

import re

from hypergumbo_core.d2_emit import LEGEND, quote, render_d2
from hypergumbo_core.role_view_select import Population, ViewEdge, ViewGraph, ViewNode
from hypergumbo_core.role_view_spec import parse_spec


def _node(i: str, *, group: str = "app", priority: int = 5, tier: str = "first_party",
          kind: str = "function", **kw: object) -> ViewNode:
    defaults: dict[str, object] = {
        "id": i, "name": i, "kind": kind, "path": f"app/{i}.py", "language": "python",
        "tier_name": tier, "line": 3, "centrality": 0.1, "priority": priority, "group": group}
    defaults.update(kw)
    return ViewNode(**defaults)  # type: ignore[arg-type]


def _view(nodes: list[ViewNode], edges: list[ViewEdge], **spec: object) -> ViewGraph:
    doc: dict[str, object] = {"name": "t", "title": "My map",
                              "population": "Counts things."}
    doc.update(spec)
    return ViewGraph(spec=parse_spec(doc, "t.yaml"), nodes=nodes, edges=edges,
                     population=Population(universe=9, landmarks=4, shown=len(nodes)))


def _declared_keys(text: str) -> set[str]:
    keys: set[str] = set()
    stack: list[str] = []
    for line in text.splitlines():
        m = re.match(r"^(\s*)([A-Za-z_][\w]*): .*\{$", line)
        if m:
            depth = len(m.group(1)) // 2
            stack = stack[:depth] + [m.group(2)]
            keys.add(".".join(stack))
    return keys


def test_quote_escapes_everything_d2_would_read() -> None:
    assert quote('a "b" \\ c') == '"a \\"b\\" \\\\ c"'
    assert quote("x\ny\tz\x7f") == '"x y z "'
    assert quote("cost ${var}") == '"cost $ {var}"'


def test_header_title_caption_and_legend() -> None:
    view = _view([_node("a")], [], description="d")
    view.notes.append("a note")
    view.entry = "main"
    view.population.seeds_matched = 1
    view.population.hidden_below_percentile = 2
    view.population.dropped_for_size = 3
    text = render_d2(view, header="first\nsecond")
    assert text.startswith("# first\n# second\ndirection: right\n")
    assert 'view_title: "My map"' in text
    caption = next(l for l in text.splitlines() if l.startswith("view_caption:"))
    for part in ("Counts things.", "1 places shown, of 9 this view admits",
                 "2 below the centrality cut", "3 left off",
                 "starting from main (1 matched)", "a note", LEGEND):
        assert part in caption
    assert "\\n" in caption and text.endswith("\n")


def test_caption_without_population_or_cuts() -> None:
    view = _view([], [], population=None)
    caption = next(l for l in render_d2(view).splitlines()
                   if l.startswith("view_caption:"))
    assert "below the centrality cut" not in caption
    assert "left off" not in caption
    assert "starting from" not in caption


def test_every_marking_has_a_non_colour_cue() -> None:
    nodes = [
        _node("seed", priority=0),
        _node("entry", priority=1, entry_role="program_start"),
        _node("io", priority=2, io=("net_send",), frameworks=("flask",)),
        _node("ext", tier="external_dep", line=None),
        _node("f", kind="file"),
        _node("untested", untested=True),
    ]
    text = render_d2(_view(nodes, []))

    def block(name: str) -> str:
        start = text.index(f': "{name}" {{')
        return text[start:text.index("}", start)]

    assert "style.stroke-width: 4" in block("seed")
    assert "style.double-border: true" in block("entry")
    assert "entry point (program_start)" in block("entry")
    assert "I/O: net_send" in block("io") and "framework: flask" in block("io")
    assert "shape: hexagon" in block("ext") and "app/ext.py;" in block("ext")
    assert "shape: page" in block("f")
    assert "style.stroke-dash: 4" in block("untested")
    assert "no test reaches it" in block("untested")


def test_node_labels() -> None:
    nodes = [_node("a", io=("fs_read",)), _node("b")]
    kinds = render_d2(_view(nodes, [], node_label="name_and_kind"))
    assert '"a\\nfunction"' in kinds
    io = render_d2(_view(nodes, [], node_label="name_and_io"))
    assert '"a\\nI/O: fs_read"' in io and ': "b" {' in io


def test_edges_reference_declared_keys_and_carry_labels() -> None:
    nodes = [_node("a"), _node("b", group=""), _node("c", group="lib")]
    edges = [
        ViewEdge("a", "b", "calls", line=7, access_mode="read"),
        ViewEdge("b", "c", "trail", hops=2),
        ViewEdge("a", "c", "calls", io_boundary="net_send"),
        ViewEdge("a", "gone", "calls"),
    ]
    text = render_d2(_view(nodes, edges, edge_label="type_and_line"))
    keys = _declared_keys(text)
    arrows = [l for l in text.splitlines() if " -> " in l]
    assert len(arrows) == 3, "an edge to a place not on the map is skipped"
    for line in arrows:
        src, rest = line.split(" -> ")
        dst = re.split(r"[:{ ]", rest, maxsplit=1)[0]
        assert src in keys | {"n2"} and dst in keys | {"n2"}
    assert any('"calls :7"' in l for l in arrows)
    assert any('"via 2"' in l and "stroke-dash: 3" in l for l in arrows)
    assert any('"net_send"' in l and "stroke:" in l for l in arrows)


def test_edge_label_modes() -> None:
    nodes = [_node("a"), _node("b")]
    edge = ViewEdge("a", "b", "reads_field", line=4, access_mode="write")
    plain = render_d2(_view(nodes, [edge], edge_label="none"))
    assert any(l.endswith("-> g1.n2") for l in plain.splitlines())
    typed = render_d2(_view(nodes, [edge], edge_label="type"))
    assert '"reads_field"' in typed
    mode = render_d2(_view(nodes, [edge], edge_label="type_and_access_mode"))
    assert '"reads_field (write)"' in mode
    no_mode = render_d2(_view(nodes, [ViewEdge("a", "b", "calls")],
                              edge_label="type_and_access_mode"))
    assert '"calls"' in no_mode


def test_keys_are_minted_not_taken_from_names() -> None:
    nodes = [_node('evil" -> x {', group='grp "q"')]
    text = render_d2(_view(nodes, []))
    assert 'g1: "grp \\"q\\"" {' in text
    assert '  n1: "evil\\" -> x {" {' in text
