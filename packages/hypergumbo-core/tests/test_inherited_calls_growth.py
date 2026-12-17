# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/inherited_calls.py
"""A call costs the classes its walk visits, not every class holding its name.

For one call the linker narrows the run's methods of the called name to
those that take its arguments (``_admitting``), then walks from the caller's
class to the first class holding one. The narrowing ran on every class of
the run holding the name, and each walker turned all the name's holders
into a dict, so a name held by H classes cost every call H: G base classes
each with an ``Init`` called from its own derived class cost G x G.

The run's index is read by class (``_RunMethods``), grouped once per name,
and the narrowing of a call is a view (``_Narrowed``) that narrows a class
when the walk first asks of it. A tie is recorded as the class it is in is
narrowed, and asking whether a member is tied narrows its class first, so
the ties seen are the ones the eager narrowing recorded.

These tests count the narrowings and the index entries read for many calls
of one common name, and check the edges drawn.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.analyze.base import make_unresolved_edge
from hypergumbo_core.import_scope import ImportScope
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers import inherited_calls
from hypergumbo_core.linkers.inherited_calls import link_inherited_calls
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_core.linkers.type_hierarchy import build_method_index


def _sym(path: str, line: int, name: str, kind: str, end: int, meta: dict | None = None) -> Symbol:
    return Symbol(
        id=f"cpp:/r/{path}:{line}-{end}:{name.replace('::', '..')}:{kind}", name=name,
        qualified_name=name, kind=kind, language="cpp", path=f"/r/{path}",
        span=Span(start_line=line, end_line=end, start_col=0, end_col=0),
        origin="test", origin_run_id="t", meta=meta,
    )


def _parameters(*types: str) -> dict:
    return {"parameters": [{"name": f"a{i}", "type": t, "default": False} for i, t in enumerate(types)]}


def _extends(child: Symbol, parent: Symbol) -> Edge:
    return Edge.create(
        src=child.id, dst=parent.id, edge_type="extends", line=1, origin="cpp-v1",
        evidence_type="ast_extends", origin_run_id="t",
    )


def _call(caller: Symbol, name: str, enclosing: str, count: int) -> Edge:
    return make_unresolved_edge(
        lang="cpp", src_id=caller.id, callee_name=name, line=caller.span.start_line,
        pass_id="p", run_id="t", enclosing_class=enclosing, argument_count=count,
    )


def _calls(symbols: list[Symbol], edges: list[Edge]) -> list[tuple[str, str]]:
    scopes = {s.path: ImportScope(module_kind="namespace") for s in symbols}
    ctx = LinkerContext(repo_root=Path("/"), symbols=symbols, edges=edges, import_scopes=scopes)
    return [(e.src, e.dst) for e in link_inherited_calls(ctx).edges if e.edge_type == "calls"]


def _common(groups: int) -> tuple[list[Symbol], list[Edge], list[tuple[str, str]]]:
    """``groups`` hierarchies ``Base_i <- Derived_i``; ``Derived_i::Run``
    calls a bare ``Init()``, which ``Base_i`` alone defines."""
    symbols: list[Symbol] = []
    edges: list[Edge] = []
    expected: list[tuple[str, str]] = []
    for i in range(groups):
        base = _sym(f"b{i}.h", 1, f"Base{i}", "class", 50, {"virtual_members": ["Init"]})
        derived = _sym(f"d{i}.h", 1, f"Derived{i}", "class", 50)
        init = _sym(f"b{i}.h", 3, f"Base{i}::Init", "method", 4, _parameters())
        run = _sym(f"d{i}.h", 3, f"Derived{i}::Run", "method", 10, _parameters())
        symbols += [base, derived, init, run]
        edges += [_extends(derived, base), _call(run, "Init", f"Derived{i}", 0)]
        expected.append((run.id, init.id))
    return symbols, edges, expected


class _Counted:
    def __init__(self, fn):  # type: ignore[no-untyped-def]
        self.fn = fn
        self.calls = 0

    def __call__(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        self.calls += 1
        return self.fn(*args, **kwargs)


def test_a_call_narrows_only_the_classes_its_walk_visits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    counted = _Counted(inherited_calls.best_by_arity)
    monkeypatch.setattr(inherited_calls, "best_by_arity", counted)
    groups = 60
    symbols, edges, expected = _common(groups)
    assert _calls(symbols, edges) == expected
    # One narrowing per class a walk visits (the derived class holds no
    # Init, so only the base is narrowed), not one per holder per call.
    assert counted.calls <= 2 * groups


class _CountedHolders(list):  # type: ignore[type-arg]
    reads = 0

    def __iter__(self):  # type: ignore[no-untyped-def]
        for entry in super().__iter__():
            type(self).reads += 1
            yield entry


def test_the_holders_of_a_common_name_are_read_once_per_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = inherited_calls.build_method_index

    def counted(*args, **kwargs):  # type: ignore[no-untyped-def]
        index = real(*args, **kwargs)
        for name, holders in index.methods_by_short_name.items():
            index.methods_by_short_name[name] = _CountedHolders(holders)
        return index

    monkeypatch.setattr(inherited_calls, "build_method_index", counted)
    groups = 60
    symbols, edges, expected = _common(groups)
    _CountedHolders.reads = 0
    assert _calls(symbols, edges) == expected
    assert _CountedHolders.reads <= 4 * groups


def test_a_tie_in_a_class_the_walk_reaches_is_still_refused() -> None:
    """Two overloads of ``To`` declaring different parameters, both taking
    one argument: a tie the count does not settle, beside many other
    holders of the name."""
    symbols: list[Symbol] = []
    edges: list[Edge] = []
    for i in range(20):
        other = _sym(f"o{i}.h", 1, f"Other{i}", "class", 50)
        symbols += [other, _sym(f"o{i}.h", 3, f"Other{i}::To", "method", 4, _parameters("int"))]
    base = _sym("b.h", 1, "Base", "class", 50)
    derived = _sym("d.h", 1, "Derived", "class", 50)
    first = _sym("b.h", 3, "Base::To", "method", 4, _parameters("A"))
    second = _sym("b.h", 5, "Base::To", "method", 6, _parameters("B"))
    run = _sym("d.h", 3, "Derived::Run", "method", 10, _parameters())
    symbols += [base, derived, first, second, run]
    edges += [_extends(derived, base), _call(run, "To", "Derived", 1)]
    assert _calls(symbols, edges) == []
    # The control: one overload is a pick.
    assert _calls([s for s in symbols if s is not second], edges) == [(run.id, first.id)]


def test_owner_of_and_by_class_read_a_plain_index_and_a_narrowed_one() -> None:
    cls = _sym("a.h", 1, "A", "class", 50)
    f = _sym("a.h", 3, "A::f", "method", 4, _parameters("int"))
    index = build_method_index([cls, f], {"A": [cls.id]}, {cls.id: cls})
    assert inherited_calls._owner_of(index, {"f"}, f.id) == cls.id
    assert inherited_calls._owner_of(index, {"f"}, "nothing") is None
    narrowed = inherited_calls._admitting(index, {"f"}, 1, "caller")
    assert inherited_calls._owner_of(narrowed, {"f", "g"}, f.id) == cls.id
    refusing = inherited_calls._admitting(index, {"f"}, 3, "caller")
    assert inherited_calls._owner_of(refusing, {"f"}, f.id) is None
    # A narrowed index holds only the names it narrowed.
    assert dict(inherited_calls._by_class(narrowed, "f")) == {cls.id: f}
    assert len(inherited_calls._by_class(narrowed, "f")) == 1
    assert len(inherited_calls._by_class(narrowed, "g")) == 0
    assert cls.id not in inherited_calls._by_class(narrowed, "g")
    assert not inherited_calls._by_class(refusing, "f")
