# SPDX-License-Identifier: AGPL-3.0-or-later
"""A call that writes its type arguments chooses among overloads by them
(WI-tosut part b).

Overloads of one name that take the argument count equally well may differ
only in how many type parameters the METHOD declares (C# ``Policy.Handle()``
beside ``Policy.Handle<TException>()``; ``Execute(Action)`` beside
``Execute<TResult>(Func<TResult>)``). No argument type decides them; the
call's explicit type arguments do. A callable states the first
(``Symbol.meta["type_arity"]``, the key a type states it with), a stub the
second (``Edge.meta["type_argument_count"]``, written by
``make_unresolved_edge``), and ``overload_arity.by_type_arguments`` drops
every overload that declares another number. A call that writes none drops
nothing (the type arguments are inferred), and a stub or a symbol that
states nothing is left alone, so a language that writes neither is
untouched. Every test has a control.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.analyze.base import make_unresolved_edge
from hypergumbo_core.axis_meta_keys import AXIS_EDGE_META, DISCIPLINE_SINGLE_WRITER, find_meta_key
from hypergumbo_core.import_scope import ImportScope
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers.inherited_calls import link_inherited_calls
from hypergumbo_core.linkers.method_call_recovery import link_method_call_recovery
from hypergumbo_core.linkers.receiver_type_dispatch import link_receiver_type_dispatch
from hypergumbo_core.linkers.registry import LinkerContext, LinkerResult
from hypergumbo_core.overload_arity import by_type_arguments, parameter_entry


def _sym(
    kind: str, name: str, path: str, lines: tuple[int, int], qualified: str,
    *, params: list[tuple[str, str]] | None = None, **meta: Any,
) -> Symbol:
    if params is not None:
        meta["parameters"] = [parameter_entry(n, t) for n, t in params]
    return Symbol(
        id=f"csharp:{path}:{lines[0]}-{lines[1]}:{name}:{kind}", name=name, kind=kind,
        language="csharp", path=path, qualified_name=qualified,
        span=Span(start_line=lines[0], end_line=lines[1], start_col=0, end_col=0),
        origin="test", origin_run_id="test-run", meta=meta or None,
    )


# ------------------------------------------------------------- the fact


def test_the_stub_states_the_type_arguments_it_writes() -> None:
    edge = make_unresolved_edge("csharp", "a", "Handle", 1, "p", "r",
                                argument_count=0, type_argument_count=1)
    assert (edge.meta or {})["type_argument_count"] == 1
    # Control: a call that writes none states 0; one that does not say, nothing.
    zero = make_unresolved_edge("csharp", "a", "Handle", 1, "p", "r", type_argument_count=0)
    assert (zero.meta or {})["type_argument_count"] == 0
    silent = make_unresolved_edge("csharp", "a", "Handle", 1, "p", "r")
    assert "type_argument_count" not in (silent.meta or {})


def test_the_key_is_registered_per_call_site_with_one_writer() -> None:
    spec = find_meta_key("type_argument_count")
    assert spec is not None and spec.axis == AXIS_EDGE_META
    assert spec.per_call_site and spec.write_discipline == DISCIPLINE_SINGLE_WRITER
    assert spec.applicable_edge_types == frozenset({"calls", "instantiates"})
    arity = find_meta_key("type_arity")
    assert arity is not None and "method" in arity.description


# ------------------------------------------------------------- the rule


def _overloads() -> list[Symbol]:
    path = "Lib/Policy.cs"
    return [
        _sym("method", "Policy.Handle", path, (3, 3), "Lib.Policy.Handle", params=[],
             type_arity=0),
        _sym("method", "Policy.Handle", path, (4, 4), "Lib.Policy.Handle", params=[],
             type_arity=1),
        _sym("method", "Policy.Handle", path, (5, 5), "Lib.Policy.Handle", params=[],
             type_arity=2),
    ]


def test_a_written_count_keeps_the_overloads_declaring_it() -> None:
    none_, one, two = _overloads()
    assert by_type_arguments([none_, one, two], 1) == [one]
    assert by_type_arguments([none_, one, two], 2) == [two]


def test_a_call_that_writes_none_or_does_not_say_drops_nothing() -> None:
    overloads = _overloads()
    assert by_type_arguments(overloads, 0) == overloads
    assert by_type_arguments(overloads, None) == overloads


def test_an_overload_that_does_not_say_is_kept() -> None:
    none_, one, _ = _overloads()
    silent = _sym("method", "Policy.Handle", "Lib/Policy.cs", (6, 6), "Lib.Policy.Handle",
                  params=[])
    assert by_type_arguments([none_, one, silent], 1) == [one, silent]


@pytest.mark.parametrize("written", [3, -1])
def test_a_count_no_overload_declares_drops_nothing(written: int) -> None:
    """The facts disagree somewhere (the method is an ancestor's, an
    extension): no overload is dropped, as for a wrong argument type."""
    overloads = _overloads()
    assert by_type_arguments(overloads, written) == overloads


# ------------------------------------------------------ the shared sites


def _world() -> dict[str, Symbol]:
    world = {s.id: s for s in _overloads()}
    world["policy"] = _sym("class", "Policy", "Lib/Policy.cs", (1, 20), "Lib.Policy",
                           type_arity=0)
    world["main"] = _sym("class", "Main", "App/Main.cs", (1, 30), "App.Main", type_arity=0)
    world["run"] = _sym("method", "Main.Run", "App/Main.cs", (2, 20), "App.Main.Run",
                        params=[], type_arity=0)
    return world


def _scopes() -> dict[str, ImportScope]:
    caller = ImportScope(own_namespace="App")
    caller.add_open_wildcard("Lib")
    return {"App/Main.cs": caller, "Lib/Policy.cs": ImportScope(own_namespace="Lib")}


def _stub(world: dict[str, Symbol], written: int | None, *, arguments: bool = True,
          **facts: Any) -> Edge:
    return make_unresolved_edge(
        "csharp", world["run"].id, "Handle", 5, "test-pass", "test-run",
        call_construct="method", argument_count=0,
        arguments=[] if arguments else None, type_argument_count=written, **facts,
    )


def _link(world: dict[str, Symbol], stubs: list[Edge]) -> LinkerResult:
    return link_inherited_calls(LinkerContext(
        repo_root=Path("/"), symbols=list(world.values()), edges=stubs,
        import_scopes=_scopes(),
    ))


def _calls(result: LinkerResult) -> list[str]:
    return [e.dst for e in result.edges if e.edge_type == "calls"]


@pytest.mark.parametrize("facts", [{"receiver_type_hint": "Policy"}, {"qualifier": "Policy"}])
def test_the_pass_binds_the_overload_of_the_written_arity(facts: dict[str, str]) -> None:
    world = _world()
    _, one, two = _overloads()
    assert _calls(_link(world, [_stub(world, 1, **facts)])) == [one.id]
    assert _calls(_link(world, [_stub(world, 2, **facts)])) == [two.id]


def test_the_pass_reads_the_count_on_a_stub_that_states_no_arguments() -> None:
    world = _world()
    _, one, _ = _overloads()
    stub = _stub(world, 1, arguments=False, receiver_type_hint="Policy")
    assert _calls(_link(world, [stub])) == [one.id]


def test_control_a_call_that_writes_none_is_a_tie() -> None:
    world = _world()
    stub = _stub(world, 0, receiver_type_hint="Policy")
    result = _link(world, [stub])
    assert _calls(result) == []
    assert [sorted(ids) for _, ids in result.refused] == [sorted(s.id for s in _overloads())]


def test_the_dispatch_linker_reads_the_count() -> None:
    """Extension methods of one name on one receiver type."""
    path = "Lib/Ext.cs"
    plain = _sym("method", "Ext.Handle", path, (2, 2), "Lib.Ext.Handle",
                 params=[("p", "Policy")], extension_receiver="Policy", type_arity=0)
    generic = _sym("method", "Ext.Handle", path, (3, 3), "Lib.Ext.Handle",
                   params=[("p", "Policy")], extension_receiver="Policy", type_arity=1)
    for p in (plain, generic):
        p.meta["parameters"][0]["receiver"] = True  # type: ignore[index]
    world = _world()
    world.update({"plain": plain, "generic": generic})

    def dispatched(written: int) -> LinkerResult:
        stub = _stub(world, written, receiver_type_hint="Policy")
        return link_receiver_type_dispatch(LinkerContext(
            repo_root=Path("/"), symbols=list(world.values()), edges=[stub],
            import_scopes=_scopes(),
        ))

    assert _calls(dispatched(1)) == [generic.id]
    # Control: a call that writes none leaves both, which the linker withholds.
    withheld = dispatched(0)
    assert _calls(withheld) == [] and len(withheld.refused) == 1


def test_the_recovery_linker_reads_the_count() -> None:
    """A stub of no receiver fact, the caller constructs ``Policy``."""
    world = _world()
    _, one, _ = _overloads()
    built = Edge.create(src=world["run"].id, dst=world["policy"].id, edge_type="calls",
                        line=3, origin="test", origin_run_id="test-run")
    contains = [Edge.create(src=world["policy"].id, dst=m.id, edge_type="contains", line=1,
                            origin="test", origin_run_id="test-run") for m in _overloads()]

    def recovered(written: int) -> LinkerResult:
        stub = make_unresolved_edge(
            "csharp", world["run"].id, "Handle", 5, "test-pass", "test-run",
            call_construct="method", argument_count=0, arguments=[],
            type_argument_count=written,
        )
        return link_method_call_recovery(LinkerContext(
            repo_root=Path("/"), symbols=list(world.values()), edges=[built, *contains, stub],
            import_scopes=_scopes(),
        ))

    assert _calls(recovered(1)) == [one.id]
    assert _calls(recovered(0)) == []
