# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/type_hierarchy.py
"""Matching C++ overloads costs work in proportion to the methods, not their square.

The pairing of an overloaded virtual with its override (``_overloads_matched``)
read the parent's methods of a name by scanning ALL the parent's methods once
per parent method, and an overriding class's by scanning all of that class's
methods once per pair, re-deriving each method's short name and parameter
types every time: a class of P methods with one child cost P x P short names,
and a wide base cost (pairs) x (the child's methods). The methods of each
class are now grouped by short name once per class, and each method's
parameter types are read once per run. These tests count those two
operations on the shapes that were quadratic, and check that the pairs
drawn are unchanged.
"""

from __future__ import annotations

import pytest

from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers import type_hierarchy
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_core.linkers.type_hierarchy import link_type_hierarchy


def _class(path: str, name: str, virtual: list[str]) -> Symbol:
    return Symbol(
        id=f"cpp:{path}:1-999:{name}:class", name=name, kind="class", language="cpp",
        path=path, span=Span(start_line=1, end_line=999, start_col=0, end_col=1),
        meta={"virtual_members": virtual},
    )


def _method(path: str, owner: str, line: int, name: str, *types: str) -> Symbol:
    return Symbol(
        id=f"cpp:{path}:{line}-{line}:{owner}::{name}:method", name=f"{owner}::{name}",
        kind="method", language="cpp", path=path,
        span=Span(start_line=line, end_line=line, start_col=2, end_col=40),
        meta={"parameters": [
            {"name": f"a{i}", "type": t, "default": False, "declarator": "*"}
            for i, t in enumerate(types)
        ]},
    )


def _extends(child: Symbol, parent: Symbol) -> Edge:
    return Edge.create(
        src=child.id, dst=parent.id, edge_type="extends", line=1, origin="cpp-v1",
        evidence_type="ast_extends", origin_run_id="test",
    )


class _Counted:
    """Wraps a module function and counts its calls."""

    def __init__(self, fn):  # type: ignore[no-untyped-def]
        self.fn = fn
        self.calls = 0

    def __call__(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        self.calls += 1
        return self.fn(*args, **kwargs)


@pytest.fixture
def counted(monkeypatch: pytest.MonkeyPatch) -> dict[str, _Counted]:
    found = {
        "short": _Counted(type_hierarchy._get_method_short_name),
        "types": _Counted(type_hierarchy.parameter_types),
    }
    monkeypatch.setattr(type_hierarchy, "_get_method_short_name", found["short"])
    monkeypatch.setattr(type_hierarchy, "parameter_types", found["types"])
    return found


def _dispatches(symbols: list[Symbol], edges: list[Edge]) -> list[tuple[str, str]]:
    result = link_type_hierarchy(LinkerContext(repo_root="/r", symbols=symbols, edges=edges))
    return [(e.src, e.dst) for e in result.edges if e.edge_type == "dispatches_to"]


def test_a_big_parent_reads_each_short_name_a_bounded_number_of_times(
    counted: dict[str, _Counted],
) -> None:
    """P distinct virtual methods, one child overriding one: short names read
    in proportion to P (was P x P)."""
    p = 300
    names = [f"m{j}" for j in range(p)]
    base, child = _class("b.h", "Base", names), _class("c.h", "C", [])
    methods = [_method("b.h", "Base", 2 + j, n, "int") for j, n in enumerate(names)]
    override = _method("c.h", "C", 2, "m0", "int")
    pairs = _dispatches([base, child, *methods, override], [_extends(child, base)])
    assert pairs == [(methods[0].id, override.id)]
    assert counted["short"].calls <= 20 * (p + 1)


def test_a_wide_base_reads_each_parameter_list_once(counted: dict[str, _Counted]) -> None:
    """M overloads of a virtual and N children overriding each: every method's
    parameter types read once (was N x M x M), and each overload pairs with
    its own override."""
    n, m = 40, 6
    base = _class("b.h", "Base", ["f"])
    parents = [_method("b.h", "Base", 2 + j, "f", f"T{j}") for j in range(m)]
    symbols: list[Symbol] = [base, *parents]
    edges: list[Edge] = []
    expected: list[tuple[str, str]] = []
    for i in range(n):
        child = _class(f"c{i}.h", f"C{i}", [])
        overrides = [_method(f"c{i}.h", f"C{i}", 2 + j, "f", f"T{j}") for j in range(m)]
        symbols += [child, *overrides]
        edges.append(_extends(child, base))
        expected += [(parents[j].id, overrides[j].id) for j in range(m)]
    pairs = _dispatches(symbols, edges)
    assert sorted(pairs) == sorted(expected)
    assert counted["types"].calls <= n * m + m


def test_a_wide_base_reads_each_childs_short_names_a_bounded_number_of_times(
    counted: dict[str, _Counted],
) -> None:
    """Three virtuals and N children of K methods each: short names read in
    proportion to all methods (was 3 x N x K on top)."""
    n, k = 30, 120
    names3 = ["QueryInterface", "AddRef", "Release"]
    base = _class("b.h", "Base", names3)
    symbols: list[Symbol] = [base, *(
        _method("b.h", "Base", 2 + j, name, "int") for j, name in enumerate(names3)
    )]
    edges = []
    for i in range(n):
        child = _class(f"c{i}.h", f"C{i}", [])
        names = names3 + [f"x{j}" for j in range(k - 3)]
        symbols += [child, *(
            _method(f"c{i}.h", f"C{i}", 2 + j, name, "int") for j, name in enumerate(names)
        )]
        edges.append(_extends(child, base))
    assert len(_dispatches(symbols, edges)) == 3 * n
    assert counted["short"].calls <= 3 * len(symbols)


def test_a_virtual_destructor_skips_a_child_with_no_methods() -> None:
    """``~Base`` dispatches to each child's destructor read from the child's
    methods by name; a child with no method at all has none to give."""
    base = _class("b.h", "Base", ["~Base"])
    dtor = _method("b.h", "Base", 2, "~Base")
    bare, child = _class("e.h", "Empty", []), _class("c.h", "C", [])
    child_dtor = _method("c.h", "C", 2, "~C")
    pairs = _dispatches(
        [base, dtor, bare, child, child_dtor], [_extends(bare, base), _extends(child, base)],
    )
    assert pairs == [(dtor.id, child_dtor.id)]
