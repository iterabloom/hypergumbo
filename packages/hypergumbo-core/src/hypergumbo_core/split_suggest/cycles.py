# SPDX-License-Identifier: AGPL-3.0-or-later
"""Parts that would import each other in a cycle, and what that costs.

A CUT LINK is a same-file link whose two units land in different parts: after
the split it is an import from the source's part to the target's part. A
CYCLE is a strongly connected group of two or more parts over the cut links.

REPORTED, NEVER MERGED (ADR-0068 ruling 3). Whether a cycle matters depends on
the language and on when each link binds, so no one automatic answer is
right, and merging the parts of a cycle undoes the reader's objective (on
cli.py it put 49% of the file back into one part). Each cycle is listed with
the links that close it, their ``binds_at``, the consequence in the file's
language, and break candidates: for every ordered pair of parts in the cycle
with links from one to the other, how many links and which units, fewest
first, so the cheapest single direction to remove is on top.

WHAT A PART IS, AND WHAT A CYCLE MEANS, BY LANGUAGE (:func:`split_unit`):

* Python: a module. Two modules importing each other with ``from m import x``
  at their top fail at load when both directions bind at load; when one
  direction binds only at call time, a lazy import or ``import m`` fixes it.
* TypeScript / JavaScript: an ES module. Bindings are live, so call-time
  uses across a cycle work; a load-time use (a base class, a decorator, a
  top-level statement) can meet a binding not yet initialised.
* Go: a file of the same package. Files of one package share one namespace,
  so a cycle between them costs nothing. (Separate packages would make it a
  compile error; this command proposes files, not packages.)
* Rust: a module of the same crate: modules may use each other freely.
* Java, Kotlin, Scala, C#: a type of the same package or namespace: types may
  use each other freely.
* C, C++: a header and source pair. Calls and pointer uses work with forward
  declarations; a base class or a by-value member needs the complete type.
* PHP: a file loaded by the autoloader: classes may use each other freely.
* Anything else: ``unknown``.

ACYCLIC IS SAID OVER WHAT WAS SEEN. ``acyclic`` is computed over the resolved
same-file links only (``acyclic_over``); an edge the analyzer never recorded
(getattr dispatch, a table of callbacks) can hide a cycle.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Mapping, Sequence

from .graph import Link

#: What one proposed part is, per language.
_SPLIT_UNIT: dict[str, str] = {
    "python": "module", "typescript": "es_module", "javascript": "es_module",
    "go": "file_same_package", "rust": "module_same_crate",
    "java": "type_same_package", "kotlin": "type_same_package", "scala": "type_same_package",
    "csharp": "type_same_package", "c": "header_source_pair", "cpp": "header_source_pair",
    "php": "file_autoloaded",
}

_FREE = {"file_same_package", "module_same_crate", "type_same_package", "file_autoloaded"}


def split_unit(language: str | None) -> str:
    """What a part is in ``language`` (module docstring)."""
    return _SPLIT_UNIT.get(language or "", "unknown")


def consequence(unit: str, load_both_ways: bool, any_load: bool) -> str:
    """What one cycle costs, from the language's split unit and when its links bind.

    ``load_both_ways``: some pair of parts in the cycle has load-time links in
    both directions. ``any_load``: some closing link binds at load.
    """
    if unit in _FREE:
        return "none"
    if unit == "module":
        return "load_failure" if load_both_ways else "lazy_import_fixes"
    if unit == "es_module":
        if load_both_ways:
            return "load_failure"
        return "load_order_hazard" if any_load else "none"
    if unit == "header_source_pair":
        return "needs_complete_type" if any_load else "needs_forward_declaration"
    return "unknown"


def _sccs(nodes: Sequence[str], succ: Mapping[str, set[str]]) -> list[list[str]]:
    """Tarjan's strongly connected components, iterative, over sorted nodes."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    out: list[list[str]] = []
    counter = 0
    for root in sorted(nodes):
        if root in index:
            continue
        work = [(root, iter(sorted(succ.get(root, set()))))]
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            node, it = work[-1]
            advanced = False
            for nxt in it:
                if nxt not in index:
                    index[nxt] = low[nxt] = counter
                    counter += 1
                    stack.append(nxt)
                    on_stack.add(nxt)
                    work.append((nxt, iter(sorted(succ.get(nxt, set())))))
                    advanced = True
                    break
                if nxt in on_stack:
                    low[node] = min(low[node], index[nxt])
            if advanced:
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[node])
            if low[node] == index[node]:
                comp: list[str] = []
                while True:
                    top = stack.pop()
                    on_stack.discard(top)
                    comp.append(top)
                    if top == node:
                        break
                out.append(sorted(comp))
    return out


def cut_links(links: Sequence[Link], part_of: Mapping[str, str]) -> list[Link]:
    """The links whose two units land in different parts."""
    return [link for link in links if part_of.get(link.src_unit) != part_of.get(link.dst_unit)]


def find(
    cut: Sequence[Link], part_of: Mapping[str, str], language: str | None,
    lines_of: Mapping[str, int],
) -> list[dict[str, Any]]:
    """Every cycle between parts, as the payload lists it (module docstring)."""
    succ: dict[str, set[str]] = defaultdict(set)
    between: dict[tuple[str, str], list[Link]] = defaultdict(list)
    for link in cut:
        a, b = part_of[link.src_unit], part_of[link.dst_unit]
        succ[a].add(b)
        between[(a, b)].append(link)
    unit = split_unit(language)
    cycles: list[dict[str, Any]] = []
    for comp in _sccs(sorted(set(part_of.values())), succ):
        if len(comp) < 2:
            continue
        members = set(comp)
        closing = [link for (a, b), ls in sorted(between.items())
                   if a in members and b in members for link in ls]
        directions: dict[str, bool] = {}
        for (a, b), ls in between.items():
            if a in members and b in members and any(link.binds_at == "load" for link in ls):
                directions[a + "->" + b] = True
        loads = [k.split("->") for k in directions]
        load_both = any([b, a] in loads for a, b in loads)
        candidates = sorted(
            ({"from_part": a, "to_part": b, "links": len(ls),
              "load_links": sum(1 for link in ls if link.binds_at == "load"),
              "units": sorted({link.src_unit for link in ls})}
             for (a, b), ls in between.items() if a in members and b in members),
            key=lambda c: (c["links"], c["load_links"], c["from_part"], c["to_part"]),
        )
        cycles.append({
            "parts": comp,
            "links": [link.as_dict() for link in closing],
            "consequence": consequence(unit, load_both, bool(directions)),
            "break_candidates": candidates,
            "merged_lines": sum(lines_of.get(p, 0) for p in comp),
        })
    return cycles
