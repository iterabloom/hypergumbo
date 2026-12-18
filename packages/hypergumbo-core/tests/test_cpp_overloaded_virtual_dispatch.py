# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/type_hierarchy.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/overload_arity.py
"""An overloaded C++ virtual dispatches to the override of ITS parameters.

A tracer base with ``Trace(Heap<Obj>*)`` and ``Trace(Heap<Val>*)`` and a
subclass overriding both had every parent overload dispatch to every override
of the name: four edges where C++ has two. Now, where the name is overloaded in
either class, a parent overload pairs with the override of the same parameter
types (spelled the same once qualifiers and top-level ``const`` are dropped),
else with the one override of its parameter count no other overload claims,
else with none. A name with one parameter list on each side pairs as before.
"""

from __future__ import annotations

from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_core.linkers.type_hierarchy import link_type_hierarchy
from hypergumbo_core.overload_arity import parameter_types


def _class(path: str, name: str, line: int, virtual: list[str]) -> Symbol:
    return Symbol(
        id=f"cpp:{path}:{line}-{line + 20}:{name}:class", name=name, kind="class",
        language="cpp", path=path, span=Span(start_line=line, end_line=line + 20, start_col=0, end_col=1),
        meta={"virtual_members": virtual},
    )


def _method(path: str, owner: str, line: int, *types: str, name: str = "Trace") -> Symbol:
    return Symbol(
        id=f"cpp:{path}:{line}-{line}:{owner}::{name}:method", name=f"{owner}::{name}",
        kind="method", language="cpp", path=path,
        span=Span(start_line=line, end_line=line, start_col=2, end_col=40),
        meta={"parameters": [
            {"name": f"a{i}", "type": t.rstrip("*&"), "default": False,
             "declarator": t[len(t.rstrip("*&")):]}
            for i, t in enumerate(types)
        ]},
    )


_BASE = _class("tracer.h", "Tracer", 1, ["Trace"])
_CHILD = _class("marker.h", "Marker", 1, [])


def _pairs(parent_methods: list[Symbol], child_methods: list[Symbol]) -> set[tuple[int, int]]:
    extends = Edge.create(
        src=_CHILD.id, dst=_BASE.id, edge_type="extends", line=1, origin="cpp-v1",
        evidence_type="ast_extends", origin_run_id="test",
    )
    symbols = [_BASE, _CHILD, *parent_methods, *child_methods]
    result = link_type_hierarchy(LinkerContext(repo_root="/r", symbols=symbols, edges=[extends]))
    line = {s.id: s.span.start_line for s in symbols}
    return {
        (line[e.src], line[e.dst]) for e in result.edges if e.edge_type == "dispatches_to"
    }


def test_each_overload_dispatches_to_its_own_override() -> None:
    parents = [_method("tracer.h", "Tracer", 3, "Heap<Obj>*"), _method("tracer.h", "Tracer", 4, "Heap<Val>*")]
    children = [_method("marker.h", "Marker", 3, "Heap<Val>*"), _method("marker.h", "Marker", 4, "Heap<Obj>*")]
    assert _pairs(parents, children) == {(3, 4), (4, 3)}


def test_spelling_that_does_not_change_the_type_is_the_same_type() -> None:
    """``Heap<Obj>* const`` overrides ``js::Heap<js::Obj>*``, and
    ``js::Heap<js::Val>*`` overrides ``Heap<Val>*``."""
    qualified = _method("tracer.h", "Tracer", 3, "x")
    qualified.meta["parameters"] = [{"name": "h", "type": "js::Heap<js::Obj>", "declarator": "*"}]
    parents = [qualified, _method("tracer.h", "Tracer", 4, "Heap<Val>*")]
    const = _method("marker.h", "Marker", 3, "x")
    const.meta["parameters"] = [{"name": "h", "type": "Heap<Obj>", "declarator": "* const"}]
    spelled = _method("marker.h", "Marker", 4, "x")
    spelled.meta["parameters"] = [{"name": "h", "type": "js::Heap<js::Val>", "declarator": "*"}]
    assert _pairs(parents, [const, spelled]) == {(3, 3), (4, 4)}


def test_one_override_of_the_count_no_other_overload_claims() -> None:
    """``Trace(Heap<Obj>*, int)`` against a child that spells the type through
    a typedef: no type matches, one override takes two parameters."""
    parents = [_method("tracer.h", "Tracer", 3, "Heap<Obj>*", "int"), _method("tracer.h", "Tracer", 4, "Heap<Val>*")]
    children = [_method("marker.h", "Marker", 3, "ObjHeap*", "int"), _method("marker.h", "Marker", 4, "Heap<Val>*")]
    assert _pairs(parents, children) == {(3, 3), (4, 4)}


def test_nothing_settles_it_no_edge() -> None:
    """Two parent overloads of one parameter, a child override of one
    parameter spelled through a typedef: either could be meant."""
    parents = [_method("tracer.h", "Tracer", 3, "Heap<Obj>*"), _method("tracer.h", "Tracer", 4, "Heap<Val>*")]
    children = [_method("marker.h", "Marker", 3, "ObjHeap*")]
    assert _pairs(parents, children) == set()


def test_a_name_with_one_parameter_list_on_each_side_pairs_as_before() -> None:
    """Control: different spellings, but neither class overloads the name."""
    parents = [_method("tracer.h", "Tracer", 3, "Heap<Obj>*")]
    children = [_method("marker.h", "Marker", 3, "ObjHeap*")]
    assert _pairs(parents, children) == {(3, 3)}


def test_normalized_parameter_types() -> None:
    method = _method("m.h", "M", 1, "mozilla::dom::Foo*", "const int", "const Bar&")
    method.meta["parameters"].append({"name": "p", "type": "struct Baz", "declarator": "* const"})
    method.meta["parameters"].append({"name": "q", "type": "Box<const ns::Item*>", "default": True})
    assert parameter_types(method, normalized=True) == ("Foo*", "int", "const Bar&", "Baz*", "Box<const Item*>")
    assert parameter_types(method) == (
        "mozilla::dom::Foo*", "constint", "constBar&", "structBaz*const", "Box<constns::Item*>",
    )
    bare = Symbol(
        id="x", name="x", kind="method", language="cpp", path="m.h",
        span=Span(start_line=1, end_line=1, start_col=0, end_col=1),
    )
    assert parameter_types(bare) is None


def test_a_parent_overload_that_records_no_parameters_pairs_with_none() -> None:
    """Its parameters unknown, nothing can say which override is its own.
    Control: its sibling, which records them, still pairs."""
    unknown = _method("tracer.h", "Tracer", 3)
    del unknown.meta["parameters"]
    parents = [unknown, _method("tracer.h", "Tracer", 4, "Heap<Val>*")]
    children = [_method("marker.h", "Marker", 3, "Heap<Obj>*"), _method("marker.h", "Marker", 4, "Heap<Val>*")]
    assert _pairs(parents, children) == {(4, 4)}


def test_one_method_of_the_name_on_each_side_pairs_whatever_its_parameters() -> None:
    """Unchanged where neither class overloads the name, even when the counts
    differ (a hiding method, not an override, which this does not judge)."""
    parents = [_method("tracer.h", "Tracer", 3, "Heap<Obj>*")]
    children = [_method("marker.h", "Marker", 3, "Heap<Obj>*", "int")]
    assert _pairs(parents, children) == {(3, 3)}
