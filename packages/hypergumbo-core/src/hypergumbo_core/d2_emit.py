# SPDX-License-Identifier: AGPL-3.0-or-later
"""Write a compiled role view (:class:`role_view_select.ViewGraph`) as D2 source.

EMIT, DON'T RENDER. Like the Markdown sketch, ``hypergumbo view`` produces
text and leaves drawing to a tool the reader already has: ``d2 view.d2
view.svg``. Nothing here runs ``d2`` or depends on it being installed.

KEYS ARE MINTED, LABELS ARE QUOTED. Every D2 key is a short generated name
(``g3`` for a group, ``g3.n17`` for a place), so no symbol name, path or
framework text from the analysed repository ever becomes D2 syntax: a name
holding ``.``, ``:``, ``{`` or ``->`` would otherwise split a key or open a
block. Text reaches the file only inside double-quoted strings, through
:func:`quote`, which escapes ``\\`` and ``"``, turns control characters into
spaces (a newline in a name would end the statement), and breaks ``${``,
which D2 reads as a variable substitution even inside double quotes and
refuses when no such variable exists.

THE LOOK BELONGS TO THE EMITTER. A spec chooses what is on the map; how each
kind of place looks is fixed here, once, for every view, and each marking
has a cue that is not colour alone (a thick border, a double border, a
dashed outline, a hexagon), so the map reads the same without colour. The
caption, printed under the map, says what the map counts (its population,
WI-kojof's rule that a view names what it stands for), what it left out and
why, and what each marking means.
"""

from __future__ import annotations

from typing import Optional

from .role_view_select import ViewEdge, ViewGraph, ViewNode

__all__ = ["LEGEND", "quote", "render_d2"]

_FILL_DEFAULT = "#e7f5ff"
_FILL_SEED = "#fff3bf"
_FILL_ENTRY = "#d3f9d8"
_FILL_IO = "#ffe3e3"
_FILL_EXTERNAL = "#e9ecef"
_FILL_GROUP = "#f8f9fa"
_STROKE_IO = "#c92a2a"

#: What each marking means, printed in every caption.
LEGEND = (
    "thick border: starting point; double border: entry point; red fill: "
    "calls I/O; hexagon: dependency code; page: file; dashed outline: no "
    "test reaches it; dashed line: a trail through places not shown"
)


def quote(text: str) -> str:
    """``text`` as one D2 double-quoted string."""
    cleaned = "".join(" " if ord(c) < 32 or ord(c) == 127 else c for c in text)
    cleaned = cleaned.replace("\\", "\\\\").replace('"', '\\"').replace("${", "$ {")
    return f'"{cleaned}"'


def _lines(*parts: str) -> str:
    """Several lines as one D2 label: each part quoted alone, joined by ``\\n``."""
    return '"' + "\\n".join(quote(p)[1:-1] for p in parts if p) + '"'


def _node_label(node: ViewNode, how: str) -> str:
    if how == "name_and_kind":
        return _lines(node.name, node.kind)
    if how == "name_and_io" and node.io:
        return _lines(node.name, "I/O: " + ", ".join(node.io))
    return quote(node.name)


def _tooltip(node: ViewNode) -> str:
    where = f"{node.path}:{node.line}" if node.line else node.path
    facts = [where, f"{node.kind}, {node.tier_name}",
             f"on the map as: {node.source}"]
    if node.entry_role:
        facts.append(f"entry point ({node.entry_role})")
    if node.io:
        facts.append("I/O: " + ", ".join(node.io))
    if node.frameworks:
        facts.append("framework: " + ", ".join(node.frameworks))
    if node.untested:
        facts.append("no test reaches it through calls")
    return quote("; ".join(f for f in facts if f))


def _node_block(key: str, node: ViewNode, how: str, indent: str) -> list[str]:
    style: list[str] = []
    shape: Optional[str] = None
    fill = _FILL_DEFAULT
    if node.tier_name != "first_party":
        shape, fill = "hexagon", _FILL_EXTERNAL
    elif node.kind == "file":
        shape = "page"
    if node.io:
        fill = _FILL_IO
    if node.entry_role:
        fill = _FILL_ENTRY
        style.append("style.double-border: true")
    if node.priority == 0:
        fill = _FILL_SEED
        style.append("style.stroke-width: 4")
    if node.untested:
        style.append("style.stroke-dash: 4")
    style.append(f'style.fill: "{fill}"')
    body = [f"tooltip: {_tooltip(node)}"]
    if shape:
        body.insert(0, f"shape: {shape}")
    body.extend(style)
    out = [f"{indent}{key}: {_node_label(node, how)} {{"]
    out.extend(f"{indent}  {line}" for line in body)
    out.append(f"{indent}}}")
    return out


def _edge_label(edge: ViewEdge, how: str) -> str:
    if how == "none":
        return ""
    if edge.hops:
        return f"via {edge.hops}"
    label = edge.io_boundary or edge.type
    if how == "type_and_line" and edge.line is not None:
        label = f"{label} :{edge.line}"
    elif how == "type_and_access_mode" and edge.access_mode:
        label = f"{label} ({edge.access_mode})"
    return label


def _caption(view: ViewGraph) -> str:
    p = view.population
    spec = view.spec
    lines = []
    if spec.population:
        lines.append(spec.population)
    lines.append(
        f"{p.shown} places shown, of {p.universe} this view admits; "
        f"{p.landmarks} landmarks found"
        + (f", {p.hidden_below_percentile} below the centrality cut"
           if p.hidden_below_percentile else "")
        + (f", {p.dropped_for_size} left off to keep the map readable "
           f"(at most {spec.suppress.max_nodes} places)" if p.dropped_for_size else ""))
    if view.entry:
        lines.append(f"starting from {view.entry!s} ({p.seeds_matched} matched)")
    lines.extend(view.notes)
    lines.append(LEGEND)
    return _lines(*lines)


def render_d2(view: ViewGraph, *, header: str = "") -> str:
    """The D2 source for ``view``. ``header`` becomes leading ``#`` comments."""
    out: list[str] = []
    for line in header.splitlines():
        out.append(f"# {line}".rstrip())
    out.append("direction: right")
    out.append("")
    out.append(f"view_title: {quote(view.spec.title)} {{")
    out.append("  shape: text")
    out.append("  near: top-center")
    out.append("  style.font-size: 24")
    out.append("}")
    out.append(f"view_caption: {_caption(view)} {{")
    out.append("  shape: text")
    out.append("  near: bottom-center")
    out.append("}")

    groups: dict[str, list[ViewNode]] = {}
    for node in view.nodes:
        groups.setdefault(node.group, []).append(node)
    keys: dict[str, str] = {}
    counter = 0
    for g_index, group in enumerate(sorted(groups), start=1):
        members = groups[group]
        out.append("")
        if group:
            out.append(f"g{g_index}: {quote(group)} {{")
            out.append(f'  style.fill: "{_FILL_GROUP}"')
            indent, prefix = "  ", f"g{g_index}."
        else:
            indent, prefix = "", ""
        for node in members:
            counter += 1
            key = f"n{counter}"
            keys[node.id] = prefix + key
            out.extend(_node_block(key, node, view.spec.node_label, indent))
        if group:
            out.append("}")

    if view.edges:
        out.append("")
    for edge in view.edges:
        src, dst = keys.get(edge.src), keys.get(edge.dst)
        if src is None or dst is None:
            continue
        label = _edge_label(edge, view.spec.edge_label)
        styles = []
        if edge.hops:
            styles.append("style.stroke-dash: 3")
        if edge.io_boundary:
            styles.append(f'style.stroke: "{_STROKE_IO}"')
        line = f"{src} -> {dst}"
        if label:
            line += f": {quote(label)}"
        if styles:
            line += " {" + "; ".join(styles) + "}"
        out.append(line)
    return "\n".join(out) + "\n"
