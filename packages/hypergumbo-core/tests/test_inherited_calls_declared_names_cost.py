# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/inherited_calls.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/_cpp_classes.py
"""What a C++ class body declares is read once per class, not once per call.

A C++ walk stops at a class whose body declares the called name and defines
no method of it (``_declared_before_defined``). It asked that of each class it
passed with ``name in list`` over the class's three member lists
(``body_declares``), for every call: a call cost the declared members of all
the ancestors it passed. Each class's declared names are now one frozenset
(``declared_member_names``), made once per run. These tests count how often
the set is made, check it answers as the lists did, and that the walk still
stops where it did.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.analyze.base import make_unresolved_edge
from hypergumbo_core.import_scope import ImportScope
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers import inherited_calls
from hypergumbo_core.linkers._cpp_classes import body_declares, declared_member_names
from hypergumbo_core.linkers.inherited_calls import link_inherited_calls
from hypergumbo_core.linkers.registry import LinkerContext


def _sym(path: str, line: int, name: str, kind: str, end: int, meta: dict | None = None) -> Symbol:
    return Symbol(
        id=f"cpp:/r/{path}:{line}-{end}:{name.replace('::', '..')}:{kind}", name=name,
        qualified_name=name, kind=kind, language="cpp", path=f"/r/{path}",
        span=Span(start_line=line, end_line=end, start_col=0, end_col=0),
        origin="test", origin_run_id="t", meta={"parameters": [], **(meta or {})},
    )


def _extends(child: Symbol, parent: Symbol) -> Edge:
    return Edge.create(
        src=child.id, dst=parent.id, edge_type="extends", line=1, origin="cpp-v1",
        evidence_type="ast_extends", origin_run_id="t",
    )


def _call(caller: Symbol, name: str, enclosing: str) -> Edge:
    return make_unresolved_edge(
        lang="cpp", src_id=caller.id, callee_name=name, line=caller.span.start_line,
        pass_id="p", run_id="t", enclosing_class=enclosing, argument_count=0,
    )


def _bound(symbols: list[Symbol], edges: list[Edge]) -> list[tuple[str, str]]:
    scopes = {s.path: ImportScope(module_kind="namespace") for s in symbols}
    ctx = LinkerContext(repo_root=Path("/"), symbols=symbols, edges=edges, import_scopes=scopes)
    return [(e.src, e.dst) for e in link_inherited_calls(ctx).edges if e.edge_type == "calls"]


def test_the_set_answers_as_the_lists_do() -> None:
    cls = _sym("a.h", 1, "A", "class", 9, {
        "virtual_members": ["Run"], "static_members": ["Make"], "declared_members": ["Get"],
    })
    for name in ("Run", "Make", "Get", "Other", "Ru"):
        assert (name in declared_member_names(cls)) is body_declares(cls, name)
    assert declared_member_names(_sym("b.h", 1, "B", "class", 9)) == frozenset()


def test_each_class_is_read_once_however_many_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """A ten-class chain whose classes declare many members, and many bare
    calls of a name none declares from the most derived class."""
    made: list[str] = []

    def counting(cls: Symbol) -> frozenset[str]:
        made.append(cls.id)
        return declared_member_names(cls)

    monkeypatch.setattr(inherited_calls, "declared_member_names", counting)
    classes = [
        _sym(f"c{i}.h", 1, f"C{i}", "class", 900,
             {"declared_members": [f"m{i}_{j}" for j in range(200)]})
        for i in range(10)
    ]
    edges = [_extends(classes[i], classes[i - 1]) for i in range(1, 10)]
    callers = [_sym("c9.h", 10 + 2 * j, f"C9::Run{j}", "method", 11 + 2 * j) for j in range(300)]
    edges += [_call(caller, "Elsewhere", "C9") for caller in callers]
    assert _bound([*classes, *callers], edges) == []
    assert len(made) == len(set(made)) <= len(classes)


def test_a_declared_name_still_hides_a_base_member() -> None:
    """The walk from ``D`` stops at ``D``, which declares ``f`` and defines
    none in the run; control: without the declaration it reaches ``B::f``."""
    base = _sym("b.h", 1, "B", "class", 9, {"virtual_members": ["f"]})
    base_f = _sym("b.h", 3, "B::f", "method", 4)
    for declared, expected in ((["f"], []), ([], [base_f.id])):
        derived = _sym("d.h", 1, "D", "class", 20, {"declared_members": declared})
        run = _sym("d.h", 5, "D::Run", "method", 8)
        bound = _bound([base, base_f, derived, run], [
            _extends(derived, base), _call(run, "f", "D"),
        ])
        assert [dst for _src, dst in bound] == expected
