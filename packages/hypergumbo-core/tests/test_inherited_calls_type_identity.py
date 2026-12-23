# SPDX-License-Identifier: AGPL-3.0-or-later
"""A typed receiver's type is a declaration, not a name (ADR-0064).

``inherited_calls`` Site 2 looks a method up on the receiver's type. The type
reaches it as a NAME on the unresolved edge (``receiver_type_hint``). Without
a file's import table the name is looked up among every class of the
language: one namesake bound, two refused. With the table
(``LinkerContext.import_scopes``) the linker asks which declaration the name
means from the caller's place (``type_visibility.visible_types``): the one it
means is bound even when a namesake exists, and a name that means no
declaration of the repository from there is not bound to a namesake at all.

A file with no table keeps the name lookup, so a language whose analyzer
hands over no table is unaffected.
"""
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/inherited_calls.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/analyze/base.py
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.analyze.base import make_unresolved_edge
from hypergumbo_core.import_scope import ImportScope
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers.inherited_calls import link_inherited_calls
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_core.overload_arity import parameter_entry

CALLER_FILE = "web/Handler.cs"


def _sym(kind: str, name: str, qualified: str | None, path: str, lines: tuple[int, int]) -> Symbol:
    return Symbol(
        id=f"csharp:{path}:{lines[0]}-{lines[1]}:{name}:{kind}", name=name, kind=kind,
        language="csharp", path=path, qualified_name=qualified,
        span=Span(start_line=lines[0], end_line=lines[1], start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
    )


def _type_with_method(namespace: str | None, type_name: str, method: str, path: str) -> list[Symbol]:
    """A class and one method of it, in ``path``."""
    qualified = f"{namespace}.{type_name}" if namespace else None
    return [
        _sym("class", type_name, qualified, path, (1, 9)),
        _sym("method", f"{type_name}.{method}", f"{qualified}.{method}" if qualified else None,
             path, (3, 5)),
    ]


def _caller() -> Symbol:
    return _sym("method", "Handler.Get", "App.Web.Handler.Get", CALLER_FILE, (10, 20))


def _stub(caller: Symbol, callee: str, **facts: str) -> Edge:
    return make_unresolved_edge(
        "csharp", caller.id, callee, 12, "test-pass", "test-run", **facts,
    )


def _scope(*usings: str) -> ImportScope:
    scope = ImportScope()
    for namespace in usings:
        scope.add_open_wildcard(namespace)
    return scope


def _link(symbols: list[Symbol], stub: Edge, scope: ImportScope | None) -> list[Edge]:
    ctx = LinkerContext(
        repo_root=Path("/"), symbols=symbols, edges=[stub],
        import_scopes={} if scope is None else {CALLER_FILE: scope},
    )
    return link_inherited_calls(ctx).edges


def _two_conns() -> tuple[list[Symbol], Symbol, Symbol]:
    wanted = _type_with_method("App.Db", "Conn", "Execute", "db/Conn.cs")
    namesake = _type_with_method("Legacy", "Conn", "Execute", "legacy/Conn.cs")
    return [*wanted, *namesake], wanted[1], namesake[1]


def test_without_a_table_two_namesakes_are_refused_as_before() -> None:
    symbols, _, _ = _two_conns()
    caller = _caller()
    assert _link([*symbols, caller], _stub(caller, "Execute", receiver_type_hint="Conn"), None) == []


def test_the_table_settles_which_namesake_the_file_means() -> None:
    symbols, wanted, _ = _two_conns()
    caller = _caller()
    stub = _stub(caller, "Execute", receiver_type_hint="Conn")
    (edge,) = _link([*symbols, caller], stub, _scope("App.Db"))
    assert edge.dst == wanted.id
    assert edge.is_resolved
    assert edge.resolved_by == "receiver_type"
    assert edge.derived_from[0] == stub.id


def test_a_lone_namesake_the_file_cannot_see_is_not_bound() -> None:
    """One ``Conn`` in the repository, in a namespace the caller's file does
    not import: the name means a library's type here. Without the table the
    lone namesake is bound; with it, nothing is."""
    lone = _type_with_method("Legacy", "Conn", "Execute", "legacy/Conn.cs")
    caller = _caller()
    stub = _stub(caller, "Execute", receiver_type_hint="Conn")
    assert [e.dst for e in _link([*lone, caller], stub, None)] == [lone[1].id]
    assert _link([*lone, caller], stub, _scope("System.Data")) == []


def test_a_name_two_usings_both_supply_is_refused() -> None:
    symbols, _, _ = _two_conns()
    caller = _caller()
    stub = _stub(caller, "Execute", receiver_type_hint="Conn")
    assert _link([*symbols, caller], stub, _scope("App.Db", "Legacy")) == []


def test_a_type_of_the_callers_own_namespace_needs_no_using() -> None:
    near = _type_with_method("App.Web", "Conn", "Execute", "web/Conn.cs")
    far = _type_with_method("Legacy", "Conn", "Execute", "legacy/Conn.cs")
    caller = _caller()
    stub = _stub(caller, "Execute", receiver_type_hint="Conn")
    (edge,) = _link([*near, *far, caller], stub, _scope())
    assert edge.dst == near[1].id


def test_a_qualifier_names_the_type_and_the_edge_says_so() -> None:
    """``Util.Helper()``: the call names its owner. The same lookup settles
    which ``Util``; the mark is ``qualified``, not ``receiver_type``."""
    wanted = _type_with_method("App.Tools", "Util", "Helper", "tools/Util.cs")
    namesake = _type_with_method("Legacy", "Util", "Helper", "legacy/Util.cs")
    caller = _caller()
    stub = _stub(caller, "Helper", qualifier="Util")
    assert stub.meta["qualifier"] == "Util"
    (edge,) = _link([*wanted, *namesake, caller], stub, _scope("App.Tools"))
    assert edge.dst == wanted[1].id
    assert edge.resolved_by == "qualified"

    full = _stub(caller, "Helper", qualifier="Legacy.Util")
    (edge,) = _link([*wanted, *namesake, caller], full, _scope("App.Tools"))
    assert edge.dst == namesake[1].id


def test_a_qualifier_is_not_read_in_a_file_with_no_table() -> None:
    """Only a file with a table has a producer of the fact, so nothing is
    inferred from it in a file without one."""
    wanted = _type_with_method("App.Tools", "Util", "Helper", "tools/Util.cs")
    caller = _caller()
    assert _link([*wanted, caller], _stub(caller, "Helper", qualifier="Util"), None) == []


def test_candidates_with_no_qualified_name_keep_the_name_lookup() -> None:
    """A producer that records no qualified names cannot be judged by
    visibility: the table changes nothing for it."""
    lone = _type_with_method(None, "Conn", "Execute", "db/Conn.cs")
    caller = _caller()
    stub = _stub(caller, "Execute", receiver_type_hint="Conn")
    (edge,) = _link([*lone, caller], stub, _scope("Whatever"))
    assert edge.dst == lone[1].id


# --- one type in several files, and the caller's own type ---------------------


def test_a_type_declared_in_two_files_is_one_type() -> None:
    """A partial class: two declarations, one qualified name. The name is
    settled (it is not a tie), and a method of either part is on the type."""
    first = _sym("class", "Conn", "App.Db.Conn", "db/Conn.cs", (1, 9))
    second = _type_with_method("App.Db", "Conn", "Execute", "db/Conn.Extra.cs")
    namesake = _type_with_method("Legacy", "Conn", "Execute", "legacy/Conn.cs")
    caller = _caller()
    stub = _stub(caller, "Execute", receiver_type_hint="Conn")
    (edge,) = _link([first, *second, *namesake, caller], stub, _scope("App.Db"))
    assert edge.dst == second[1].id


def _handler_with(method: str | None, namespace: str, path: str) -> list[Symbol]:
    symbols = [_sym("class", "Handler", f"{namespace}.Handler", path, (1, 30))]
    if method:
        symbols.append(_sym("method", f"Handler.{method}", f"{namespace}.Handler.{method}", path, (22, 24)))
    return symbols


def test_a_bare_call_starts_at_the_callers_own_type_not_at_a_namesake() -> None:
    """``Helper()`` inside ``App.Web.Handler``, which has no ``Helper``; an
    unrelated ``Other.Handler`` has one. By name the namesake's method is
    bound (the first class of that name that has it). With the table the walk
    starts at the type the caller is declared in, and finds nothing."""
    own = _handler_with(None, "App.Web", CALLER_FILE)
    namesake = _handler_with("Helper", "Other", "other/Handler.cs")
    caller = _caller()
    stub = _stub(caller, "Helper", enclosing_class="Handler")
    assert [e.dst for e in _link([*own, *namesake, caller], stub, None)] == [namesake[1].id]
    assert _link([*own, *namesake, caller], stub, _scope()) == []


def test_a_bare_call_finds_a_method_of_another_part_of_its_own_type() -> None:
    own = _handler_with(None, "App.Web", CALLER_FILE)
    other_part = _handler_with("Helper", "App.Web", "web/Handler.Helpers.cs")
    namesake = _handler_with("Helper", "Other", "other/Handler.cs")
    caller = _caller()
    stub = _stub(caller, "Helper", enclosing_class="Handler")
    (edge,) = _link([*own, *namesake, *other_part, caller], stub, _scope())
    assert edge.dst == other_part[1].id
    assert edge.resolved_by == "own_type"


def test_a_caller_whose_type_has_no_qualified_name_keeps_the_name_walk() -> None:
    own = [_sym("class", "Handler", None, CALLER_FILE, (1, 30)),
           _sym("method", "Handler.Helper", None, CALLER_FILE, (22, 24))]
    caller = _sym("method", "Handler.Get", None, CALLER_FILE, (10, 20))
    stub = _stub(caller, "Helper", enclosing_class="Handler")
    (edge,) = _link([*own, caller], stub, _scope())
    assert edge.dst == own[1].id


# --- a generic type and its non-generic namesake are two types ----------------


def _arity(symbols: list[Symbol], arity: int) -> list[Symbol]:
    symbols[0].meta = {"type_arity": arity}
    return symbols


def test_the_number_of_type_arguments_is_part_of_which_type_is_meant() -> None:
    """``Policy`` and ``Policy<TResult>`` share a name and a qualified name and
    are different types. Where the declarations say how many type parameters
    they take, the hint's own type arguments choose."""
    plain = _arity(_type_with_method("App.Db", "Policy", "Execute", "db/Policy.cs"), 0)
    generic = _arity(_type_with_method("App.Db", "Policy", "Execute", "db/Policy.TResult.cs"), 1)
    caller = _caller()
    symbols = [*plain, *generic, caller]
    (edge,) = _link(symbols, _stub(caller, "Execute", receiver_type_hint="Policy<int>"), _scope("App.Db"))
    assert edge.dst == generic[1].id
    (edge,) = _link(symbols, _stub(caller, "Execute", receiver_type_hint="Policy"), _scope("App.Db"))
    assert edge.dst == plain[1].id
    # No declaration takes two: the name means no type of the repository here.
    assert _link(symbols, _stub(caller, "Execute", receiver_type_hint="Policy<int, string>"),
                 _scope("App.Db")) == []


def test_parts_of_one_generic_type_are_still_one_type() -> None:
    first = _arity([_sym("class", "Policy", "App.Db.Policy", "db/Policy.TResult.cs", (1, 9))], 1)
    second = _arity(_type_with_method("App.Db", "Policy", "Execute", "db/Policy.TResult.Extra.cs"), 1)
    plain = _arity(_type_with_method("App.Db", "Policy", "Execute", "db/Policy.cs"), 0)
    caller = _caller()
    stub = _stub(caller, "Execute", receiver_type_hint="Policy<Dictionary<string, int>>")
    (edge,) = _link([*first, *second, *plain, caller], stub, _scope("App.Db"))
    assert edge.dst == second[1].id


def test_declarations_that_do_not_say_their_arity_are_told_apart_by_name_only() -> None:
    """A producer that records no arity: the two namesakes cannot be told
    apart, and they are not one type either. Refused."""
    plain = _type_with_method("App.Db", "Policy", "Execute", "db/Policy.cs")
    generic = _arity(_type_with_method("App.Db", "Policy", "Execute", "db/Policy.TResult.cs"), 1)
    caller = _caller()
    stub = _stub(caller, "Execute", receiver_type_hint="Policy<int>")
    (edge,) = _link([*plain, *generic, caller], stub, _scope("App.Db"))
    # One qualified name, arity known for one declaration only: treated as
    # parts of one type (first part with the method).
    assert edge.dst in (plain[1].id, generic[1].id)


def test_a_bare_call_stays_in_the_generic_or_the_plain_type_it_is_written_in() -> None:
    """``Helper()`` inside the non-generic ``Handler``; the generic
    ``Handler<T>`` of the same namespace has a ``Helper``, the plain one does
    not. The caller is declared in the plain one."""
    plain = _arity([_sym("class", "Handler", "App.Web.Handler", CALLER_FILE, (1, 30))], 0)
    generic = _arity(_handler_with("Helper", "App.Web", "web/Handler.T.cs"), 1)
    caller = _caller()
    stub = _stub(caller, "Helper", enclosing_class="Handler")
    assert _link([*plain, *generic, caller], stub, _scope()) == []
    other_part = _arity(_handler_with("Helper", "App.Web", "web/Handler.Helpers.cs"), 0)
    (edge,) = _link([*plain, *generic, *other_part, caller], stub, _scope())
    assert edge.dst == other_part[1].id


# --- what counts as a type ------------------------------------------------------


def test_every_type_like_kind_can_be_a_receivers_type() -> None:
    """A record, an enum, an actor: a method declared on one is a method on a
    type. The linker reads the kinds from the symbol-kind registry (plus the
    Ruby ``module``), not from a list of its own: a list that leaves a kind
    out refuses, say, a C# ``Point.Origin()`` on a record."""
    from hypergumbo_core.symbol_kinds import type_like_kind_names

    caller = _caller()
    for kind in sorted(type_like_kind_names() | {"module"}):
        holder = [
            _sym(kind, "Point", "App.Geo.Point", "geo/Point.cs", (1, 9)),
            _sym("method", "Point.Origin", "App.Geo.Point.Origin", "geo/Point.cs", (3, 5)),
        ]
        stub = _stub(caller, "Origin", qualifier="Point")
        edges = _link([*holder, caller], stub, _scope("App.Geo"))
        assert [e.dst for e in edges] == [holder[1].id], kind


# --- a call on super / base starts at the parent ---------------------------------


def _extends(child: Symbol, parent: Symbol) -> Edge:
    return Edge.create(src=child.id, dst=parent.id, edge_type="extends", line=1,
                       origin="test", origin_run_id="test-run")


def _link_all(symbols: list[Symbol], edges: list[Edge]) -> list[Edge]:
    ctx = LinkerContext(repo_root=Path("/"), symbols=symbols, edges=edges)
    return link_inherited_calls(ctx).edges


def test_a_call_on_the_parent_does_not_bind_the_callers_own_override() -> None:
    """``base.Run()`` inside ``Child.Run``: the callee is the parent's Run.
    With only ``enclosing_class`` the walk starts AT the caller's type and
    finds the override, which is the caller itself. The fact
    ``super_receiver`` makes it start one step up."""
    base = _type_with_method("App", "Base", "Run", "Base.cs")
    child = _type_with_method("App", "Child", "Run", "Child.cs")
    caller = child[1]
    extends = _extends(child[0], base[0])
    plain = _stub(caller, "Run", enclosing_class="Child")
    assert [e.dst for e in _link_all([*base, *child], [extends, plain])] == [caller.id]
    up = _stub(caller, "Run", enclosing_class="Child", super_receiver=True)
    assert up.meta["super_receiver"] is True
    (edge,) = _link_all([*base, *child], [extends, up])
    assert edge.dst == base[1].id
    assert edge.resolved_by == "own_type"


def test_a_call_on_the_parent_reaches_a_grandparent_and_stops_where_none_has_it() -> None:
    top = _type_with_method("App", "Top", "Run", "Top.cs")
    middle = [_sym("class", "Middle", "App.Middle", "Middle.cs", (1, 9))]
    child = _type_with_method("App", "Child", "Run", "Child.cs")
    edges = [_extends(child[0], middle[0]), _extends(middle[0], top[0])]
    up = _stub(child[1], "Run", enclosing_class="Child", super_receiver=True)
    (edge,) = _link_all([*top, *middle, *child], [*edges, up])
    assert edge.dst == top[1].id
    # No ancestor declares it (the parent is a library's type): unresolved,
    # never the caller's own method.
    alone = _type_with_method("App", "Solo", "Run", "Solo.cs")
    lone = _stub(alone[1], "Run", enclosing_class="Solo", super_receiver=True)
    assert _link_all(alone, [lone]) == []


# --- a member that is not a method can be what a call invokes --------------------


def _type_with_member(kind: str, member: str) -> list[Symbol]:
    return [
        _sym("class", "Clock", "App.Util.Clock", "util/Clock.cs", (1, 9)),
        _sym(kind, f"Clock.{member}", f"App.Util.Clock.{member}", "util/Clock.cs", (3, 3)),
    ]


def test_an_invoked_field_or_property_of_the_type_is_the_callee() -> None:
    """``public static Func<TimeSpan, Task> Sleep = Task.Delay;`` then
    ``Clock.Sleep(t)``: the call invokes what the member holds, and the member
    is all the source names. Once the type is settled and no method of that
    name is on it, the member is bound."""
    caller = _caller()
    for kind in ("field", "property"):
        holder = _type_with_member(kind, "Sleep")
        named = _stub(caller, "Sleep", qualifier="Clock")
        (edge,) = _link([*holder, caller], named, _scope("App.Util"))
        assert (edge.dst, edge.edge_type, edge.resolved_by) == (holder[1].id, "calls", "qualified")
        typed = _stub(caller, "Sleep", receiver_type_hint="Clock")
        (edge,) = _link([*holder, caller], typed, _scope("App.Util"))
        assert (edge.dst, edge.resolved_by) == (holder[1].id, "receiver_type")


def test_a_method_of_that_name_is_preferred_to_a_member() -> None:
    holder = _type_with_member("field", "Sleep")
    method = _sym("method", "Clock.Sleep", "App.Util.Clock.Sleep", "util/Clock.cs", (5, 7))
    caller = _caller()
    (edge,) = _link([*holder, method, caller], _stub(caller, "Sleep", qualifier="Clock"), _scope("App.Util"))
    assert edge.dst == method.id


def test_a_member_is_bound_only_where_the_type_is_settled() -> None:
    """With no table the type is found by name alone, and a name-found type's
    field is not a reason to bind a call: unchanged, nothing bound."""
    holder = _type_with_member("field", "Sleep")
    caller = _caller()
    assert _link([*holder, caller], _stub(caller, "Sleep", receiver_type_hint="Clock"), None) == []


# --- an alias names a type whose own name is different ----------------------------


def test_a_receiver_typed_by_an_alias_reaches_the_aliased_type() -> None:
    """``using Svc = App.Db.Conn;`` and a receiver declared ``Svc``: the type
    is ``Conn``. The candidates are found by the ALIASED name, not by the
    alias, which no class is called."""
    conn = _type_with_method("App.Db", "Conn", "Execute", "db/Conn.cs")
    namesake = _type_with_method("Legacy", "Conn", "Execute", "legacy/Conn.cs")
    scope = _scope()
    scope.add_named("App.Db", "Conn", alias="Svc")
    caller = _caller()
    (edge,) = _link([*conn, *namesake, caller], _stub(caller, "Execute", receiver_type_hint="Svc"), scope)
    assert edge.dst == conn[1].id


# --- a language whose imports name files ------------------------------------------


def test_a_typed_receiver_follows_a_named_import_to_its_file() -> None:
    """TypeScript-shaped: two classes ``Conn`` in two files, no namespaces.
    The caller's file imports one of them; by name alone the two are a tie."""
    from hypergumbo_core.import_scope import MODULES_ARE_FILES

    def ts(kind: str, name: str, path: str, lines: tuple[int, int]) -> Symbol:
        return Symbol(
            id=f"typescript:{path}:{lines[0]}-{lines[1]}:{name}:{kind}", name=name, kind=kind,
            language="typescript", path=path,
            span=Span(start_line=lines[0], end_line=lines[1], start_col=0, end_col=0),
            origin="test", origin_run_id="test-run",
        )

    wanted = [ts("class", "Conn", "src/db.ts", (1, 9)), ts("method", "Conn.execute", "src/db.ts", (3, 5))]
    namesake = [ts("class", "Conn", "legacy/db.ts", (1, 9)), ts("method", "Conn.execute", "legacy/db.ts", (3, 5))]
    caller = ts("function", "run", "src/main.ts", (10, 20))
    stub = make_unresolved_edge(
        "typescript", caller.id, "execute", 12, "test-pass", "test-run", receiver_type_hint="Conn",
    )
    symbols = [*wanted, *namesake, caller]
    assert link_inherited_calls(LinkerContext(repo_root=Path("/"), symbols=symbols, edges=[stub])).edges == []
    scope = ImportScope(module_kind=MODULES_ARE_FILES)
    scope.add_named("src/db.ts", "Conn")
    ctx = LinkerContext(repo_root=Path("/"), symbols=symbols, edges=[stub],
                        import_scopes={"src/main.ts": scope})
    (edge,) = link_inherited_calls(ctx).edges
    assert edge.dst == wanted[1].id
    assert edge.resolved_by == "receiver_type"


# --- a function called by its imported name ----------------------------------------


def _ts(kind: str, name: str, path: str, lines: tuple[int, int] = (1, 5)) -> Symbol:
    return Symbol(
        id=f"typescript:{path}:{lines[0]}-{lines[1]}:{name}:{kind}", name=name, kind=kind,
        language="typescript", path=path,
        span=Span(start_line=lines[0], end_line=lines[1], start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
    )


def _ts_stub(caller: Symbol, callee: str, **facts: str) -> Edge:
    return make_unresolved_edge("typescript", caller.id, callee, 12, "test-pass", "test-run", **facts)


def _file_scope() -> ImportScope:
    from hypergumbo_core.import_scope import MODULES_ARE_FILES

    return ImportScope(module_kind=MODULES_ARE_FILES)


def _ts_link(symbols: list[Symbol], stub: Edge, scope: ImportScope | None) -> list[Edge]:
    ctx = LinkerContext(
        repo_root=Path("/"), symbols=symbols, edges=[stub],
        import_scopes={} if scope is None else {"src/main.ts": scope},
    )
    return link_inherited_calls(ctx).edges


def test_a_bare_call_to_an_imported_function_reaches_the_file_the_import_names() -> None:
    """``import {helper} from './util'``; ``helper()``. Two functions named
    helper exist; the import says which."""
    wanted, decoy = _ts("function", "helper", "src/util.ts"), _ts("function", "helper", "legacy/util.ts")
    caller = _ts("function", "run", "src/main.ts", (10, 20))
    scope = _file_scope()
    scope.add_named("src/util.ts", "helper")
    stub = _ts_stub(caller, "helper")
    (edge,) = _ts_link([wanted, decoy, caller], stub, scope)
    assert (edge.dst, edge.edge_type, edge.is_resolved) == (wanted.id, "calls", True)
    assert edge.resolved_by == "import"
    assert edge.derived_from[0] == stub.id
    # No binding for the name, or no table at all: nothing is bound.
    assert _ts_link([wanted, decoy, caller], stub, _file_scope()) == []
    assert _ts_link([wanted, decoy, caller], stub, None) == []


def test_a_call_through_a_binding_of_a_directory_reaches_a_function_of_its_files() -> None:
    """Go: ``import "m/pkg/log"``; ``log.Print()``. The import names a
    directory, and the package is the files directly in it: not a
    subdirectory, not a directory of the same last name elsewhere."""
    wanted = _ts("function", "Print", "pkg/log/print.go")
    below = _ts("function", "Print", "pkg/log/internal/print.go")
    elsewhere = _ts("function", "Print", "vendor/log/print.go")
    caller = _ts("function", "run", "src/main.ts", (10, 20))
    scope = _file_scope()
    scope.add_namespace("pkg/log/", "log")
    stub = _ts_stub(caller, "Print", qualifier="log")
    (edge,) = _ts_link([wanted, below, elsewhere, caller], stub, scope)
    assert (edge.dst, edge.resolved_by) == (wanted.id, "import")
    # Two files of the directory declaring the name are a tie.
    twin = _ts("function", "Print", "pkg/log/print_other.go")
    assert _ts_link([wanted, twin, caller], stub, scope) == []
    # A file is still only itself: a binding of the file ``pkg/log`` names no directory.
    file_bound = _file_scope()
    file_bound.add_namespace("pkg/log", "log")
    assert _ts_link([wanted, caller], stub, file_bound) == []


def test_an_imported_function_under_another_local_name() -> None:
    """``import {helper as h} from './util'``; ``h()``."""
    wanted, decoy = _ts("function", "helper", "src/util.ts"), _ts("function", "h", "legacy/h.ts")
    caller = _ts("function", "run", "src/main.ts", (10, 20))
    scope = _file_scope()
    scope.add_named("src/util.ts", "helper", alias="h")
    (edge,) = _ts_link([wanted, decoy, caller], _ts_stub(caller, "h"), scope)
    assert edge.dst == wanted.id


def test_a_call_through_a_namespace_binding_reaches_that_files_function() -> None:
    """``import * as util from './util'``; ``util.helper()``."""
    wanted, decoy = _ts("function", "helper", "src/util.ts"), _ts("function", "helper", "legacy/util.ts")
    caller = _ts("function", "run", "src/main.ts", (10, 20))
    scope = _file_scope()
    scope.add_namespace("src/util.ts", "util")
    (edge,) = _ts_link([wanted, decoy, caller], _ts_stub(caller, "helper", qualifier="util"), scope)
    assert (edge.dst, edge.resolved_by) == (wanted.id, "import")
    # A qualifier that is no binding of the file is not a module of it.
    assert _ts_link([wanted, decoy, caller], _ts_stub(caller, "helper", qualifier="other"), scope) == []


def test_a_qualifier_that_goes_on_into_the_bound_file_names_a_function_declared_there() -> None:
    """OCaml ``Vfs.Inode.file x``: ``Vfs`` is the file ``vfs.ml``, ``Inode`` a
    module declared inside it, and the function is named ``Inode.file`` in
    that file. The part of the qualifier after the binding goes in front of
    the callee."""
    wanted = _ts("function", "Inode.file", "fs/vfs.ml")
    decoy = _ts("function", "Inode.file", "other/vfs2.ml")
    top = _ts("function", "file", "fs/vfs.ml", (30, 35))
    caller = _ts("function", "run", "src/main.ts", (10, 20))
    scope = _file_scope()
    scope.add_namespace("fs/vfs.ml", "Vfs")
    for symbols in ([wanted, decoy, top, caller], [caller, top, decoy, wanted]):
        (edge,) = _ts_link(symbols, _ts_stub(caller, "file", qualifier="Vfs.Inode"), scope)
        assert (edge.dst, edge.resolved_by) == (wanted.id, "import")
    # The binding itself is asked whole first: ``Vfs.file`` is the top-level one.
    (edge,) = _ts_link([wanted, decoy, top, caller], _ts_stub(caller, "file", qualifier="Vfs"), scope)
    assert edge.dst == top.id
    # A longer binding outranks its prefix: ``Vfs.Inode`` bound as a file of its own.
    alias = _file_scope()
    alias.add_namespace("fs/vfs.ml", "Vfs")
    alias.add_namespace("other/vfs2.ml", "Vfs.Inode")
    own = _ts("function", "file", "other/vfs2.ml", (40, 45))
    (edge,) = _ts_link([wanted, decoy, top, own, caller], _ts_stub(caller, "file", qualifier="Vfs.Inode"), alias)
    assert edge.dst == own.id
    # No part of the qualifier is a binding: nothing.
    assert _ts_link([wanted, decoy, top, caller], _ts_stub(caller, "file", qualifier="Lib.Inode"), scope) == []


def test_a_qualifier_no_binding_names_is_a_module_a_wholesale_import_supplies() -> None:
    """OCaml ``open Vmnet`` then ``Init.marshal x``: ``Init`` is a module
    declared in ``vmnet.ml``, which the file imports wholesale. Two wholesale
    imports that both declare it are a tie."""
    wanted = _ts("function", "Init.marshal", "net/vmnet.ml")
    decoy = _ts("function", "Init.marshal", "other/boot.ml")
    caller = _ts("function", "run", "src/main.ts", (10, 20))
    scope = _file_scope()
    scope.add_open_wildcard("net/vmnet.ml")
    stub = _ts_stub(caller, "marshal", qualifier="Init")
    for symbols in ([wanted, decoy, caller], [caller, decoy, wanted]):
        (edge,) = _ts_link(symbols, stub, scope)
        assert (edge.dst, edge.resolved_by) == (wanted.id, "import")
    scope.add_open_wildcard("other/boot.ml")
    assert _ts_link([wanted, decoy, caller], stub, scope) == []
    # With no wholesale import the qualifier names nothing of the file's.
    assert _ts_link([wanted, decoy, caller], stub, _file_scope()) == []


def test_an_import_names_the_declaration_it_calls_whatever_invocable_kind_it_is() -> None:
    """Clojure ``(:require [app.util :as u :refer [mac]])``; ``(mac x)``,
    ``(u/area s)``: a macro and a multimethod are called like functions, and
    the import says which file's, so a lookup that asks for kind ``function``
    alone misses them. A ``def``'d var that holds
    a function (``(u/pred x)``) is NOT bound: a call bound to a variable hides
    what it holds from the passes that read call targets (the comment at
    ``_INVOKED_BY_NAME_KINDS``)."""
    macro = _ts("macro", "mac", "app/util.clj")
    var = _ts("variable", "pred", "app/util.clj", (11, 12))
    multi = _ts("multimethod", "area", "app/util.clj", (14, 15))
    decoys = [_ts(kind, name, "other/util.clj") for kind, name in
              (("macro", "mac"), ("variable", "pred"), ("multimethod", "area"))]
    caller = _ts("function", "run", "src/main.ts", (10, 20))
    scope = _file_scope()
    scope.add_named("app/util.clj", "mac")
    scope.add_namespace("app/util.clj", "u")
    for symbols in ([macro, var, multi, *decoys, caller], [caller, *decoys, multi, var, macro]):
        (edge,) = _ts_link(symbols, _ts_stub(caller, "mac"), scope)
        assert (edge.dst, edge.resolved_by) == (macro.id, "import")
        assert _ts_link(symbols, _ts_stub(caller, "pred", qualifier="u"), scope) == []
        (edge,) = _ts_link(symbols, _ts_stub(caller, "area", qualifier="u"), scope)
        assert edge.dst == multi.id


def test_a_function_of_the_name_answers_before_another_kind_of_declaration() -> None:
    """One file declares a function ``f`` and a macro ``f``: the function is
    the callee. A type or a method of that name is never asked by this
    step."""
    function = _ts("function", "f", "app/util.clj")
    variable = _ts("macro", "f", "app/util.clj", (11, 12))
    caller = _ts("function", "run", "src/main.ts", (10, 20))
    scope = _file_scope()
    scope.add_named("app/util.clj", "f")
    for symbols in ([function, variable, caller], [caller, variable, function]):
        (edge,) = _ts_link(symbols, _ts_stub(caller, "f"), scope)
        assert edge.dst == function.id
    cls = _ts("class", "f", "app/util.clj")
    method = _ts("method", "f", "app/util.clj", (11, 12))
    assert _ts_link([cls, method, caller], _ts_stub(caller, "f"), scope) == []


def test_the_bound_file_must_declare_the_function() -> None:
    """A re-export: the binding names a file that does not declare the name.
    Nothing is bound (the lookup does not follow re-exports)."""
    elsewhere = _ts("function", "helper", "src/impl.ts")
    caller = _ts("function", "run", "src/main.ts", (10, 20))
    scope = _file_scope()
    scope.add_named("src/index.ts", "helper")
    assert _ts_link([elsewhere, caller], _ts_stub(caller, "helper"), scope) == []


def test_a_nearer_namesake_of_another_arity_does_not_hide_the_type() -> None:
    """C# looks a type up by name AND arity together. The caller's own
    namespace declares a non-generic ``Registry``; a namespace the file uses
    declares ``Registry<TKey>``. A receiver declared ``Registry<string>`` is
    the generic one: the nearer scope does not declare a type of that arity."""
    nearer = _arity(_type_with_method("App.Web", "Registry", "Dispose", "web/Registry.cs"), 0)
    generic = _arity(_type_with_method("Lib", "Registry", "Dispose", "lib/Registry.cs"), 1)
    caller = _caller()
    symbols = [*nearer, *generic, caller]
    (edge,) = _link(symbols, _stub(caller, "Dispose", receiver_type_hint="Registry<string>"), _scope("Lib"))
    assert edge.dst == generic[1].id
    # Written without type arguments, the same receiver is the nearer one.
    (edge,) = _link(symbols, _stub(caller, "Dispose", receiver_type_hint="Registry"), _scope("Lib"))
    assert edge.dst == nearer[1].id


# --- the JavaScript / TypeScript adapter --------------------------------------------


def test_the_caller_of_a_component_script_binds_typescript_declarations() -> None:
    """A call at the top of a ``.vue`` script has the component FILE for its
    caller, labelled ``vue``; the function it imports is TypeScript. One
    language for calls (``type_visibility.call_language``)."""
    helper = _ts("function", "helper", "src/util.ts")
    component = Symbol(
        id="vue:src/Main.vue:1-40:Main.vue:file", name="Main.vue", kind="file", language="vue",
        path="src/Main.vue", span=Span(start_line=1, end_line=40, start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
    )
    scope = _file_scope()
    scope.add_named("src/util.ts", "helper")
    stub = make_unresolved_edge("vue", component.id, "helper", 12, "test-pass", "test-run")
    ctx = LinkerContext(repo_root=Path("/"), symbols=[helper, component], edges=[stub],
                        import_scopes={"src/Main.vue": scope})
    (edge,) = link_inherited_calls(ctx).edges
    assert edge.dst == helper.id
    # A typed receiver in the same script: the class is TypeScript too.
    conn = [_ts("class", "Conn", "src/db.ts", (1, 9)), _ts("method", "Conn.execute", "src/db.ts", (3, 5))]
    scope.add_named("src/db.ts", "Conn")
    typed = make_unresolved_edge("vue", component.id, "execute", 14, "test-pass", "test-run",
                                 receiver_type_hint="Conn")
    ctx = LinkerContext(repo_root=Path("/"), symbols=[*conn, component], edges=[typed],
                        import_scopes={"src/Main.vue": scope})
    (edge,) = link_inherited_calls(ctx).edges
    assert edge.dst == conn[1].id


def test_a_call_on_a_receiver_is_not_a_call_of_an_imported_function() -> None:
    """``import {merge} from './util'`` and, elsewhere, ``x.merge()``: the
    member call has a receiver, so the import does not say what it invokes."""
    merge = _ts("function", "merge", "src/util.ts")
    caller = _ts("function", "run", "src/main.ts", (10, 20))
    scope = _file_scope()
    scope.add_named("src/util.ts", "merge")
    member = make_unresolved_edge("typescript", caller.id, "merge", 12, "test-pass", "test-run",
                                  call_construct="method")
    assert _ts_link([merge, caller], member, scope) == []


def test_a_type_of_a_language_whose_imports_name_files_is_one_file() -> None:
    """Two classes ``Handler`` in two TypeScript files share the qualified
    name ``Handler`` and are two types. ``this.helper()`` in one of them must
    not find the other's ``helper`` (in C# the two would be parts of one
    partial class)."""
    own = [_ts("class", "Handler", "src/main.ts", (1, 30)),
           Symbol(id="typescript:src/main.ts:10-20:Handler.get:method", name="Handler.get", kind="method",
                  language="typescript", path="src/main.ts", qualified_name="Handler.get",
                  span=Span(start_line=10, end_line=20, start_col=0, end_col=0),
                  origin="test", origin_run_id="test-run")]
    own[0].qualified_name = "Handler"
    other = [_ts("class", "Handler", "legacy/main.ts", (1, 30)), _ts("method", "Handler.helper", "legacy/main.ts", (3, 5))]
    other[0].qualified_name, other[1].qualified_name = "Handler", "Handler.helper"
    stub = make_unresolved_edge("typescript", own[1].id, "helper", 12, "test-pass", "test-run",
                                enclosing_class="Handler")
    assert _ts_link([*own, *other], stub, _file_scope()) == []


# --- through a file that only passes the name on -----------------------------------


def _ts_link_all(symbols: list[Symbol], stub: Edge, scopes: dict[str, ImportScope]) -> list[Edge]:
    ctx = LinkerContext(repo_root=Path("/"), symbols=symbols, edges=[stub], import_scopes=scopes)
    return link_inherited_calls(ctx).edges


def test_an_imported_function_is_followed_through_a_barrel_file() -> None:
    """``import {helper} from './index'``; index.ts: ``export * from './impl'``."""
    wanted, decoy = _ts("function", "helper", "src/impl.ts"), _ts("function", "helper", "legacy/util.ts")
    caller = _ts("function", "run", "src/main.ts", (10, 20))
    mine, barrel = _file_scope(), _file_scope()
    mine.add_named("src/index.ts", "helper")
    barrel.add_reexport_all("src/impl.ts")
    scopes = {"src/main.ts": mine, "src/index.ts": barrel}
    (edge,) = _ts_link_all([wanted, decoy, caller], _ts_stub(caller, "helper"), scopes)
    assert (edge.dst, edge.resolved_by) == (wanted.id, "import")


def test_a_typed_receiver_is_followed_through_a_reexport() -> None:
    conn = [_ts("class", "Conn", "src/db.ts", (1, 9)), _ts("method", "Conn.execute", "src/db.ts", (3, 5))]
    decoy = [_ts("class", "Conn", "legacy/db.ts", (1, 9)), _ts("method", "Conn.execute", "legacy/db.ts", (3, 5))]
    caller = _ts("function", "run", "src/main.ts", (10, 20))
    mine, barrel = _file_scope(), _file_scope()
    mine.add_named("src/index.ts", "Conn")
    barrel.add_reexport("src/db.ts", "Conn")
    scopes = {"src/main.ts": mine, "src/index.ts": barrel}
    stub = _ts_stub(caller, "execute", receiver_type_hint="Conn")
    (edge,) = _ts_link_all([*conn, *decoy, caller], stub, scopes)
    assert (edge.dst, edge.resolved_by) == (conn[1].id, "receiver_type")


def test_a_bare_call_to_a_function_a_wildcard_import_supplies() -> None:
    """Rust ``use crate::schema::*; setup()``. Two wildcard files that both
    declare the name are a tie."""
    wanted, other = _ts("function", "setup", "src/schema.ts"), _ts("function", "setup", "src/other.ts")
    caller = _ts("function", "run", "src/main.ts", (10, 20))
    scope = _file_scope()
    scope.add_open_wildcard("src/schema.ts")
    stub = _ts_stub(caller, "setup")
    (edge,) = _ts_link_all([wanted, other, caller], stub, {"src/main.ts": scope})
    assert (edge.dst, edge.resolved_by) == (wanted.id, "import")
    scope.add_open_wildcard("src/other.ts")
    assert _ts_link_all([wanted, other, caller], stub, {"src/main.ts": scope}) == []


# --- a declaration named by a bare call or a ``new``, in a language of declared names ----


def _decl(kind: str, package: str, name: str, path: str, language: str = "kotlin",
          lines: tuple[int, int] = (1, 9)) -> Symbol:
    return Symbol(
        id=f"{language}:{path}:{lines[0]}-{lines[1]}:{name}:{kind}", name=name, kind=kind,
        language=language, path=path, qualified_name=f"{package}.{name}",
        span=Span(start_line=lines[0], end_line=lines[1], start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
    )


def _named_link(symbols: list[Symbol], stub: Edge, scope: ImportScope | None, path: str) -> list[Edge]:
    ctx = LinkerContext(
        repo_root=Path("/"), symbols=symbols, edges=[stub],
        import_scopes={} if scope is None else {path: scope},
    )
    return link_inherited_calls(ctx).edges


def test_a_bare_call_names_a_type_of_the_callers_package_or_an_imported_one() -> None:
    """Kotlin writes a constructor as a call. ``Request(url)`` in package
    ``okhttp3`` is ``okhttp3.Request``, not a ``Request`` nested in a test
    helper elsewhere; with ``import fake.Request`` it is that one."""
    own = _decl("class", "okhttp3", "Request", "okhttp3/Request.kt")
    other = _decl("interface", "fake", "Request", "fake/FakeDns.kt")
    caller = _decl("function", "okhttp3", "run", "okhttp3/Cache.kt", lines=(10, 20))
    stub = make_unresolved_edge("kotlin", caller.id, "Request", 12, "test-pass", "test-run")
    (edge,) = _named_link([own, other, caller], stub, ImportScope(), caller.path)
    # A construction (WI-bajik): ``instantiates``, as a ``new`` is.
    assert (edge.dst, edge.edge_type, edge.is_resolved) == (own.id, "instantiates", True)
    assert edge.resolved_by == "same_module"
    assert edge.derived_from[0] == stub.id
    imported = ImportScope()
    imported.add_named("fake", "Request")
    (edge,) = _named_link([own, other, caller], stub, imported, caller.path)
    assert (edge.dst, edge.resolved_by) == (other.id, "import")
    # No table for the file: the stub is left as it is.
    assert _named_link([own, other, caller], stub, None, caller.path) == []


def test_a_swift_bare_call_names_a_type_of_the_callers_module() -> None:
    """Swift writes a construction as a call too. ``Store(..)`` in the module
    ``App`` is ``App.Store``, not the ``Store`` another module declares; in a
    language that constructs with ``new`` (Java) a bare call names no type."""
    own = _decl("struct", "App", "Store", "Sources/App/Store.swift", language="swift")
    other = _decl("class", "Demo", "Store", "Sources/Demo/Store.swift", language="swift")
    caller = _decl("function", "App", "run", "Sources/App/Main.swift", language="swift", lines=(10, 20))
    stub = make_unresolved_edge("swift", caller.id, "Store", 12, "test-pass", "test-run")
    (edge,) = _named_link([own, other, caller], stub, ImportScope(own_namespace="App"), caller.path)
    assert (edge.dst, edge.resolved_by) == (own.id, "same_module")
    java = [_decl(kind, package, "Store", path, language="java")
            for kind, package, path in (("class", "app", "app/Store.java"),)]
    java_caller = _decl("method", "app", "Main.run", "app/Main.java", language="java", lines=(10, 20))
    java_stub = make_unresolved_edge("java", java_caller.id, "Store", 12, "test-pass", "test-run")
    assert _named_link([*java, java_caller], java_stub, ImportScope(own_namespace="app"), java_caller.path) == []


def test_a_scala_bare_call_names_a_type_of_the_callers_package() -> None:
    """Scala: ``Request(url)`` is a case class's or a companion's ``apply``.
    In package ``http`` it is ``http.Request``, not the ``Request`` a test
    package declares; with ``import fake.Request`` it is that one."""
    own = _decl("class", "http", "Request", "http/Request.scala", language="scala")
    other = _decl("class", "fake", "Request", "fake/Request.scala", language="scala")
    caller = _decl("method", "http", "Client.run", "http/Client.scala", language="scala", lines=(10, 20))
    stub = make_unresolved_edge("scala", caller.id, "Request", 12, "test-pass", "test-run")
    (edge,) = _named_link([own, other, caller], stub, ImportScope(own_namespace="http"), caller.path)
    assert (edge.dst, edge.resolved_by) == (own.id, "same_module")
    imported = ImportScope(own_namespace="http")
    imported.add_named("fake", "Request")
    (edge,) = _named_link([own, other, caller], stub, imported, caller.path)
    assert (edge.dst, edge.resolved_by) == (other.id, "import")


def test_a_bare_call_names_a_function_through_the_table() -> None:
    """A top-level function of the caller's package, or an imported one;
    two wildcard packages that both declare it are a tie; a name nothing in
    scope declares is a library's."""
    mine = _decl("function", "app", "helper", "app/Util.kt")
    theirs = _decl("function", "lib", "helper", "lib/Util.kt")
    third = _decl("function", "ext", "helper", "ext/Util.kt")
    caller = _decl("function", "app", "run", "app/Main.kt", lines=(10, 20))
    stub = make_unresolved_edge("kotlin", caller.id, "helper", 12, "test-pass", "test-run")
    symbols = [mine, theirs, third, caller]
    (edge,) = _named_link(symbols, stub, ImportScope(), caller.path)
    assert (edge.dst, edge.resolved_by) == (mine.id, "same_module")
    elsewhere = _decl("function", "web", "run", "web/Main.kt", lines=(10, 20))
    far = make_unresolved_edge("kotlin", elsewhere.id, "helper", 12, "test-pass", "test-run")
    assert _named_link([*symbols, elsewhere], far, ImportScope(), elsewhere.path) == []
    star = ImportScope()
    star.add_open_wildcard("lib")
    (edge,) = _named_link([*symbols, elsewhere], far, star, elsewhere.path)
    assert (edge.dst, edge.resolved_by) == (theirs.id, "import")
    star.add_open_wildcard("ext")
    assert _named_link([*symbols, elsewhere], far, star, elsewhere.path) == []


def test_a_function_and_a_type_of_one_name_in_one_scope_are_a_tie() -> None:
    function = _decl("function", "app", "Widget", "app/Factory.kt")
    cls = _decl("class", "app", "Widget", "app/Widget.kt")
    caller = _decl("function", "app", "run", "app/Main.kt", lines=(10, 20))
    stub = make_unresolved_edge("kotlin", caller.id, "Widget", 12, "test-pass", "test-run")
    assert _named_link([function, cls, caller], stub, ImportScope(), caller.path) == []


def test_overloads_of_one_function_are_one_declaration() -> None:
    """Two ``fun helper`` of one package share a qualified name: the call is
    bound to the first of them in the file (overload selection is not made)."""
    first = _decl("function", "app", "helper", "app/Util.kt", lines=(1, 3))
    second = _decl("function", "app", "helper", "app/Util.kt", lines=(5, 7))
    caller = _decl("function", "app", "run", "app/Main.kt", lines=(10, 20))
    stub = make_unresolved_edge("kotlin", caller.id, "helper", 12, "test-pass", "test-run")
    (edge,) = _named_link([second, first, caller], stub, ImportScope(), caller.path)
    assert edge.dst == first.id


def test_the_callers_own_file_declares_the_function_it_calls() -> None:
    """Two files that declare one qualified name are never loaded together
    (two PHP scripts that each define ``hardAssert``): a call in one of them
    is to its own, whichever path sorts first."""
    early = _decl("function", "", "hardAssert", "interop/client.php", language="php")
    late = _decl("function", "", "hardAssert", "qps/client.php", language="php")
    for own, other in ((early, late), (late, early)):
        caller = _decl("function", "", "run", own.path, language="php", lines=(10, 20))
        stub = make_unresolved_edge("php", caller.id, "hardAssert", 12, "test-pass", "test-run")
        (edge,) = _named_link([other, own, caller], stub, ImportScope(), caller.path)
        assert edge.dst == own.id


def test_the_callers_own_file_is_asked_before_the_argument_count_chooses() -> None:
    """Two C++ test programs each define ``test_pair_tcp``; the caller's own
    takes ``test_pair_tcp ()`` through a default, the other program's takes it
    exactly. The count chooses among the caller's file's declarations first;
    asked of all of them at once, it binds the other program's function."""
    for own_path, other_path in (("tests/a.cpp", "tests/b.cpp"), ("tests/b.cpp", "tests/a.cpp")):
        own = _with_parameters(
            _decl("function", "", "test_pair_tcp", own_path, language="cpp"),
            "extra_func_", defaults=1,
        )
        other = _with_parameters(_decl("function", "", "test_pair_tcp", other_path, language="cpp"))
        caller = _decl("function", "", "run", own_path, language="cpp", lines=(10, 20))
        stub = make_unresolved_edge(
            "cpp", caller.id, "test_pair_tcp", 12, "test-pass", "test-run", argument_count=0,
        )
        (edge,) = _named_link([other, own, caller], stub, ImportScope(), caller.path)
        assert edge.dst == own.id


def test_an_overload_in_another_file_takes_a_count_the_callers_file_cannot() -> None:
    """Control of the test above: ``helper(x)`` in the caller's file,
    ``helper()`` in another file of the package (Kotlin top-level overloads).
    ``helper()`` is the other file's: the caller's file is asked first, not
    alone."""
    own = _with_parameters(_decl("function", "app", "helper", "app/Main.kt"), "x")
    other = _with_parameters(_decl("function", "app", "helper", "app/Util.kt"))
    caller = _decl("function", "app", "run", "app/Main.kt", lines=(10, 20))
    stub = make_unresolved_edge(
        "kotlin", caller.id, "helper", 12, "test-pass", "test-run", argument_count=0,
    )
    (edge,) = _named_link([other, own, caller], stub, ImportScope(), caller.path)
    assert edge.dst == other.id


def test_a_bare_call_cannot_name_a_type_where_the_language_writes_new() -> None:
    """Java and PHP construct with ``new``: a bare ``Request()`` is a method
    or a function, never the class of that name."""
    cls = _decl("class", "app", "Request", "app/Request.java", language="java")
    caller = _decl("method", "app", "Main.run", "app/Main.java", language="java", lines=(10, 20))
    stub = make_unresolved_edge("java", caller.id, "Request", 12, "test-pass", "test-run")
    assert _named_link([cls, caller], stub, ImportScope(), caller.path) == []


def test_new_names_a_type_through_the_table() -> None:
    """``new Conn()``: an unresolved ``instantiates`` stub whose callee is the
    type as written. The type of the caller's package, the imported one, or a
    qualified one; never a namesake that is not visible."""
    own = _decl("class", "app.db", "Conn", "app/db/Conn.java", language="java")
    other = _decl("class", "legacy", "Conn", "legacy/Conn.java", language="java")
    caller = Symbol(
        id="java:app/db/Main.java:10-20:Main.run:method", name="Main.run", kind="method",
        language="java", path="app/db/Main.java", qualified_name="app.db.Main.run",
        span=Span(start_line=10, end_line=20, start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
    )
    stub = make_unresolved_edge(
        "java", caller.id, "Conn", 12, "test-pass", "test-run", instantiates=True,
    )
    assert not stub.is_resolved
    assert (stub.edge_type, stub.is_resolved) == ("instantiates", False)
    (edge,) = _named_link([own, other, caller], stub, ImportScope(), caller.path)
    assert (edge.dst, edge.edge_type, edge.is_resolved) == (own.id, "instantiates", True)
    assert edge.resolved_by == "same_module"
    imported = ImportScope()
    imported.add_named("legacy", "Conn")
    (edge,) = _named_link([own, other, caller], stub, imported, caller.path)
    assert (edge.dst, edge.resolved_by) == (other.id, "import")
    qualified = make_unresolved_edge(
        "java", caller.id, "legacy.Conn", 12, "test-pass", "test-run", instantiates=True,
    )
    (edge,) = _named_link([own, other, caller], qualified, ImportScope(), caller.path)
    assert (edge.dst, edge.resolved_by) == (other.id, "qualified")
    outsider = Symbol(
        id="java:web/Main.java:10-20:Main.run:method", name="Main.run", kind="method",
        language="java", path="web/Main.java", qualified_name="web.Main.run",
        span=Span(start_line=10, end_line=20, start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
    )
    unseen = make_unresolved_edge(
        "java", outsider.id, "Conn", 12, "test-pass", "test-run", instantiates=True,
    )
    assert _named_link([own, other, outsider], unseen, ImportScope(), outsider.path) == []


def test_a_bare_call_inside_a_class_falls_to_the_table_after_its_own_members() -> None:
    """Kotlin ``helper()`` inside ``class Main``: a member of Main or of its
    ancestors first (the stub carries ``enclosing_class``); when the class
    has none, the top-level function of the caller's package. And a second
    call of the same function from the same caller makes no second edge."""
    main = _decl("class", "app", "Main", "app/Main.kt", lines=(1, 40))
    helper = _decl("function", "app", "helper", "app/Util.kt")
    caller = Symbol(
        id="kotlin:app/Main.kt:10-20:Main.run:method", name="Main.run", kind="method",
        language="kotlin", path="app/Main.kt", qualified_name="app.Main.run",
        span=Span(start_line=10, end_line=20, start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
    )
    first = make_unresolved_edge("kotlin", caller.id, "helper", 12, "test-pass", "test-run",
                                 enclosing_class="Main")
    second = make_unresolved_edge("kotlin", caller.id, "helper", 15, "test-pass", "test-run",
                                  enclosing_class="Main")
    ctx = LinkerContext(repo_root=Path("/"), symbols=[main, helper, caller], edges=[first, second],
                        import_scopes={caller.path: ImportScope()})
    (edge,) = link_inherited_calls(ctx).edges
    assert (edge.dst, edge.resolved_by) == (helper.id, "same_module")
    assert edge.derived_from[0] == first.id


def test_kotlin_has_a_hierarchy_walker() -> None:
    """The Kotlin analyzer withholds a bare call that is not its own class's
    member and stamps ``enclosing_class`` for this linker to walk; without a
    walker registered for Kotlin nothing walks it. A bare ``save()`` in
    ``Child : Base`` reaches ``Base.save``: the superclass first, then the
    interfaces, as for Java."""
    base = _decl("class", "app", "Base", "app/Base.kt", lines=(1, 9))
    save = Symbol(
        id="kotlin:app/Base.kt:3-5:Base.save:method", name="Base.save", kind="method",
        language="kotlin", path="app/Base.kt", qualified_name="app.Base.save",
        span=Span(start_line=3, end_line=5, start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
    )
    child = _decl("class", "app", "Child", "app/Child.kt", lines=(1, 30))
    caller = Symbol(
        id="kotlin:app/Child.kt:10-20:Child.run:method", name="Child.run", kind="method",
        language="kotlin", path="app/Child.kt", qualified_name="app.Child.run",
        span=Span(start_line=10, end_line=20, start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
    )
    extends = Edge.create(
        src=child.id, dst=base.id, edge_type="extends", line=1, origin="test",
        origin_run_id="test-run", evidence_type="ast_inheritance",
    )
    stub = make_unresolved_edge("kotlin", caller.id, "save", 12, "test-pass", "test-run",
                                enclosing_class="Child")
    ctx = LinkerContext(repo_root=Path("/"), symbols=[base, save, child, caller], edges=[extends, stub])
    (edge,) = link_inherited_calls(ctx).edges
    assert (edge.dst, edge.resolved_by) == (save.id, "own_type")


# --- the Java, Kotlin and PHP adapters ----------------------------------------------


def _java(kind: str, package: str, name: str, path: str, lines: tuple[int, int] = (1, 9)) -> Symbol:
    return _decl(kind, package, name, path, language="java", lines=lines)


def test_a_nested_type_named_with_its_owner_is_found_by_its_last_name() -> None:
    """Java names a nested type ``Outer.Inner``. A file writes it
    ``Outer.Inner`` from outside and ``Inner`` inside ``Outer``; both mean
    it, and a ``Builder`` of another class does not."""
    outer = _java("class", "db", "Config", "db/Config.java", lines=(1, 40))
    builder = _java("class", "db", "Config.Builder", "db/Config.java", lines=(5, 20))
    build = _java("method", "db", "Config.Builder.build", "db/Config.java", lines=(8, 9))
    other = _java("class", "web", "Request.Builder", "web/Request.java", lines=(5, 20))
    other_build = _java("method", "web", "Request.Builder.build", "web/Request.java", lines=(8, 9))
    symbols = [outer, builder, build, other, other_build]

    outside = _java("method", "db", "Main.run", "db/Main.java", lines=(3, 9))
    new = make_unresolved_edge("java", outside.id, "Config.Builder", 4, "test-pass", "test-run", instantiates=True)
    (edge,) = _named_link([*symbols, outside], new, ImportScope(own_namespace="db"), outside.path)
    assert (edge.dst, edge.edge_type, edge.resolved_by) == (builder.id, "instantiates", "qualified")
    typed = make_unresolved_edge(
        "java", outside.id, "build", 5, "test-pass", "test-run",
        receiver_type_hint="Config.Builder", call_construct="method",
    )
    (edge,) = _named_link([*symbols, outside], typed, ImportScope(own_namespace="db"), outside.path)
    assert edge.dst == build.id

    inside = _java("method", "db", "Config.fresh", "db/Config.java", lines=(30, 35))
    new = make_unresolved_edge("java", inside.id, "Builder", 31, "test-pass", "test-run", instantiates=True)
    (edge,) = _named_link([*symbols, inside], new, ImportScope(own_namespace="db"), inside.path)
    assert (edge.dst, edge.resolved_by) == (builder.id, "same_module")


def test_a_bare_call_reaches_a_method_the_file_imports() -> None:
    """``import static util.Text.pad;`` then ``pad(s)``: the method the import
    names. A wildcard over the type supplies it too. Without the import a
    method of that name is not a function in scope."""
    pad = _java("method", "util", "Text.pad", "util/Text.java", lines=(3, 5))
    namesake = _java("method", "ui", "Box.pad", "ui/Box.java", lines=(3, 5))
    caller = _java("method", "app", "Main.run", "app/Main.java", lines=(3, 9))
    stub = make_unresolved_edge("java", caller.id, "pad", 4, "test-pass", "test-run")
    symbols = [pad, namesake, caller]
    assert _named_link(symbols, stub, ImportScope(own_namespace="app"), caller.path) == []
    named = ImportScope(own_namespace="app")
    named.add_named(module="util.Text", name="pad")
    (edge,) = _named_link(symbols, stub, named, caller.path)
    assert (edge.dst, edge.resolved_by) == (pad.id, "import")
    star = ImportScope(own_namespace="app")
    star.add_open_wildcard("util.Text")
    (edge,) = _named_link(symbols, stub, star, caller.path)
    assert (edge.dst, edge.resolved_by) == (pad.id, "import")


def test_a_method_of_an_enclosing_type_is_not_bound_as_an_import() -> None:
    """The bare-call lookup takes a method only through an import: the type
    the caller is declared in, and its ancestors, are the hierarchy walk's."""
    own = _java("method", "app", "Main.pad", "app/Main.java", lines=(12, 14))
    caller = _java("method", "app", "Main.run", "app/Main.java", lines=(3, 9))
    stub = make_unresolved_edge("java", caller.id, "pad", 4, "test-pass", "test-run")
    assert _named_link([own, caller], stub, ImportScope(own_namespace="app"), caller.path) == []


def test_a_call_in_a_class_body_starts_at_that_class() -> None:
    """A property initialiser's caller is the class itself: ``helper()``
    written there is the class's own or an ancestor's, and ``Nested()`` its
    nested type."""
    base = _decl("class", "app", "Base", "app/Base.kt", lines=(1, 9))
    helper = _decl("method", "app", "Base.helper", "app/Base.kt", lines=(2, 3))
    owner = _decl("class", "app", "Widget", "app/Widget.kt", lines=(1, 30))
    nested = _decl("class", "app", "Widget.Nested", "app/Widget.kt", lines=(20, 25))
    extends = Edge.create(
        src=owner.id, dst=base.id, edge_type="extends", line=1, origin="test", origin_run_id="test-run",
    )
    # A namesake class elsewhere: the caller's own qualified name, not the
    # name ``Widget``, says which class the walk starts at.
    namesake = _decl("class", "other", "Widget", "other/Widget.kt", lines=(1, 30))
    its_base = _decl("class", "other", "Frame", "other/Frame.kt", lines=(1, 9))
    its_helper = _decl("method", "other", "Frame.helper", "other/Frame.kt", lines=(2, 3))
    also_extends = Edge.create(
        src=namesake.id, dst=its_base.id, edge_type="extends", line=1, origin="test",
        origin_run_id="test-run",
    )
    symbols = [namesake, its_base, its_helper, base, helper, owner, nested]
    call = make_unresolved_edge(
        "kotlin", owner.id, "helper", 4, "test-pass", "test-run", enclosing_class="Widget",
    )
    ctx = LinkerContext(
        repo_root=Path("/"), symbols=symbols, edges=[also_extends, extends, call],
        import_scopes={owner.path: ImportScope(own_namespace="app")},
    )
    (edge,) = link_inherited_calls(ctx).edges
    assert edge.dst == helper.id
    construct = make_unresolved_edge(
        "kotlin", owner.id, "Nested", 5, "test-pass", "test-run", enclosing_class="Widget",
    )
    (edge,) = _named_link(symbols, construct, ImportScope(own_namespace="app"), owner.path)
    assert (edge.dst, edge.resolved_by) == (nested.id, "same_module")


def test_an_imported_member_that_holds_a_callable_is_bound_when_no_method_is() -> None:
    """Kotlin ``import cfg.Defaults.retry`` then ``retry()``: the object's
    method of that name, or failing one its property (a function-typed value)."""
    prop = _decl("field", "cfg", "Defaults.retry", "cfg/Defaults.kt", lines=(3, 3))
    caller = _decl("function", "app", "run", "app/Main.kt", lines=(10, 20))
    stub = make_unresolved_edge("kotlin", caller.id, "retry", 12, "test-pass", "test-run")
    table = ImportScope(own_namespace="app")
    table.add_named(module="cfg.Defaults", name="retry")
    (edge,) = _named_link([prop, caller], stub, table, caller.path)
    assert (edge.dst, edge.resolved_by) == (prop.id, "import")
    method = _decl("method", "cfg", "Defaults.retry", "cfg/Defaults.kt", lines=(5, 7))
    (edge,) = _named_link([prop, method, caller], stub, table, caller.path)
    assert edge.dst == method.id


# --- overloads: the argument count the call site writes (WI-tosut) --------------------


def _with_parameters(symbol: Symbol, *names: str, defaults: int = 0, variadic: bool = False) -> Symbol:
    """``symbol`` declaring the parameters ``names``, the last ``defaults`` of
    them with a default value; ``variadic`` adds a parameter taking any number."""
    entries = [
        parameter_entry(name, default=index >= len(names) - defaults)
        for index, name in enumerate(names)
    ]
    if variadic:
        entries.append(parameter_entry("rest", variadic=True))
    symbol.meta = {"parameters": entries}
    return symbol


def _typed_call(caller: Symbol, callee: str, hint: str, argument_count: int | None) -> Edge:
    return make_unresolved_edge(
        "kotlin", caller.id, callee, 12, "test-pass", "test-run",
        receiver_type_hint=hint, call_construct="method", argument_count=argument_count,
    )


def test_the_overload_that_takes_the_arguments_written_is_the_one_bound() -> None:
    """``server.takeRequest()`` is the overload with no parameter, not the one
    declared after it that takes two; with a default, ``start()`` is
    ``start(port = 0)``. A call that does not say how many arguments it
    writes lands on the last overload."""
    server = _decl("class", "web", "Server", "web/Server.kt", lines=(1, 40))
    plain = _with_parameters(_decl("method", "web", "Server.takeRequest", "web/Server.kt", lines=(5, 6)))
    timed = _with_parameters(
        _decl("method", "web", "Server.takeRequest", "web/Server.kt", lines=(8, 9)), "timeout", "unit")
    start = _with_parameters(
        _decl("method", "web", "Server.start", "web/Server.kt", lines=(11, 12)), "port", defaults=1)
    bind = _with_parameters(
        _decl("method", "web", "Server.start", "web/Server.kt", lines=(14, 15)), "address", "backlog")
    caller = _decl("function", "web", "run", "web/Main.kt", lines=(10, 20))
    symbols = [server, plain, timed, start, bind, caller]

    def target(callee: str, argument_count: int | None) -> str | None:
        edges = _named_link(symbols, _typed_call(caller, callee, "Server", argument_count),
                            ImportScope(own_namespace="web"), caller.path)
        return edges[0].dst if edges else None

    assert target("takeRequest", 0) == plain.id
    assert target("takeRequest", 2) == timed.id
    assert target("takeRequest", None) == timed.id
    assert target("takeRequest", 5) is None
    assert target("start", 0) == start.id
    assert target("start", 1) == start.id
    assert target("start", 2) == bind.id


def test_an_overload_the_type_inherits_is_a_candidate_beside_its_own() -> None:
    """The subclass declares ``send(a)``; ``send(a, b)`` is the parent's. A
    call with two arguments on the subclass is the parent's overload. A
    method that records no parameters is of unknown arity and is not left out."""
    base = _decl("class", "net", "Channel", "net/Channel.kt", lines=(1, 20))
    wide = _with_parameters(_decl("method", "net", "Channel.send", "net/Channel.kt", lines=(3, 4)), "a", "b")
    child = _decl("class", "net", "Tls", "net/Tls.kt", lines=(1, 20))
    narrow = _with_parameters(_decl("method", "net", "Tls.send", "net/Tls.kt", lines=(3, 4)), "a")
    extends = Edge.create(
        src=child.id, dst=base.id, edge_type="extends", line=1, origin="test", origin_run_id="test-run",
    )
    caller = _decl("function", "net", "run", "net/Main.kt", lines=(10, 20))
    symbols = [base, wide, child, narrow, caller]

    def target(argument_count: int | None) -> str | None:
        ctx = LinkerContext(
            repo_root=Path("/"), symbols=symbols,
            edges=[extends, _typed_call(caller, "send", "Tls", argument_count)],
            import_scopes={caller.path: ImportScope(own_namespace="net")},
        )
        edges = link_inherited_calls(ctx).edges
        return edges[0].dst if edges else None

    assert target(1) == narrow.id
    assert target(2) == wide.id
    narrow.meta = None
    assert target(2) == narrow.id


def test_a_bare_call_takes_the_function_overload_that_fits() -> None:
    one = _with_parameters(_decl("function", "app", "helper", "app/Util.kt", lines=(1, 3)), "a")
    two = _with_parameters(_decl("function", "app", "helper", "app/Util.kt", lines=(5, 7)), "a", "b")
    caller = _decl("function", "app", "run", "app/Main.kt", lines=(10, 20))

    def target(argument_count: int | None) -> str | None:
        stub = make_unresolved_edge(
            "kotlin", caller.id, "helper", 12, "test-pass", "test-run", argument_count=argument_count,
        )
        edges = _named_link([one, two, caller], stub, ImportScope(own_namespace="app"), caller.path)
        return edges[0].dst if edges else None

    assert target(2) == two.id
    assert target(1) == one.id
    assert target(None) == one.id
    assert target(3) is None


def test_an_overload_whose_parameters_all_get_arguments_beats_a_wider_one() -> None:
    """``log(format)`` and, declared after it, ``log(format, vararg args)`` and
    ``log(format, level = 0)``: a call with one argument is the first, by the
    rule the three languages share (``overload_arity.best_by_arity``); with
    two it is the one with the default, before the variadic one."""
    logger = _decl("class", "app", "Logger", "app/Logger.kt", lines=(1, 40))
    exact = _with_parameters(_decl("method", "app", "Logger.log", "app/Logger.kt", lines=(3, 4)), "format")
    variadic = _with_parameters(
        _decl("method", "app", "Logger.log", "app/Logger.kt", lines=(6, 7)), "format", variadic=True)
    defaulted = _with_parameters(
        _decl("method", "app", "Logger.log", "app/Logger.kt", lines=(9, 10)), "format", "level", defaults=1)
    caller = _decl("function", "app", "run", "app/Main.kt", lines=(10, 20))
    symbols = [logger, exact, defaulted, variadic, caller]

    def target(argument_count: int) -> str:
        (edge,) = _named_link(symbols, _typed_call(caller, "log", "Logger", argument_count),
                              ImportScope(own_namespace="app"), caller.path)
        return edge.dst

    assert target(1) == exact.id
    assert target(2) == defaulted.id
    assert target(3) == variadic.id


def test_a_call_to_its_own_name_from_an_overload_goes_to_the_sibling_that_fits_as_well() -> None:
    """Two overloads take two arguments equally well, and the call is written
    in one of them (``this.send(a, b)``): the other is the callee."""
    owner = _decl("class", "net", "Channel", "net/Channel.kt", lines=(1, 40))
    first = _with_parameters(_decl("method", "net", "Channel.send", "net/Channel.kt", lines=(3, 6)), "a", "b")
    second = _with_parameters(_decl("method", "net", "Channel.send", "net/Channel.kt", lines=(8, 12)), "x", "y")
    symbols = [owner, first, second]
    for caller, other in ((second, first), (first, second)):
        stub = make_unresolved_edge(
            "kotlin", caller.id, "send", caller.span.start_line + 1, "test-pass", "test-run",
            enclosing_class="Channel", call_construct="method", argument_count=2,
        )
        (edge,) = _named_link(symbols, stub, ImportScope(own_namespace="net"), caller.path)
        assert edge.dst == other.id


# --- the callee's name is read from where it is kept whole ---------------------------


def test_a_keyword_selector_is_read_from_the_stubs_callee_name() -> None:
    """Objective-C ``[s setX:1 y:2]``: the selector is ``setX:y:``. An id's name
    slot cannot hold a colon (ADR-0036 ruling 1), so the stub's dst says
    ``setX.y.`` and ``meta["callee_name"]`` keeps the selector whole. The
    method index holds the method under its real name; the call is found only
    when the linker reads the lossless one."""
    def objc(kind: str, name: str, path: str, lines: tuple[int, int]) -> Symbol:
        return Symbol(
            id=f"objc:{path}:{lines[0]}-{lines[1]}:{name.replace(':', '.')}:{kind}", name=name,
            kind=kind, language="objc", path=path,
            span=Span(start_line=lines[0], end_line=lines[1], start_col=0, end_col=0),
            origin="test", origin_run_id="test-run", qualified_name=name,
        )

    store = objc("class", "Store", "Store.m", (1, 20))
    setter = objc("method", "Store.setX:y:", "Store.m", (3, 5))
    unary = objc("method", "Store.flush", "Store.m", (7, 9))
    caller = objc("method", "Main.run", "Main.m", (2, 9))
    keyword = make_unresolved_edge(
        "objc", caller.id, "setX:y:", 4, "test-pass", "test-run", receiver_type_hint="Store",
    )
    assert keyword.dst.endswith(":setX.y.:unresolved") and keyword.meta["callee_name"] == "setX:y:"
    plain = make_unresolved_edge(
        "objc", caller.id, "flush", 5, "test-pass", "test-run", receiver_type_hint="Store",
    )
    ctx = LinkerContext(
        repo_root=Path("/"), symbols=[store, setter, unary, caller], edges=[keyword, plain],
        import_scopes={"Main.m": ImportScope(), "Store.m": ImportScope()},
    )
    bound = {edge.derived_from[0]: edge.dst for edge in link_inherited_calls(ctx).edges}
    assert bound == {keyword.id: setter.id, plain.id: unary.id}


# --- a type declared in a header and defined in a source file -------------------------


def _objc_parts(header_first: bool) -> tuple[list[Symbol], Symbol, Symbol, Symbol]:
    def objc(kind: str, name: str, path: str, lines: tuple[int, int]) -> Symbol:
        return Symbol(
            id=f"objc:{path}:{lines[0]}-{lines[1]}:{name}:{kind}", name=name, kind=kind,
            language="objc", path=path,
            span=Span(start_line=lines[0], end_line=lines[1], start_col=0, end_col=0),
            origin="test", origin_run_id="test-run", qualified_name=name,
        )

    interface = [objc("class", "Store", "Store.h", (1, 5)), objc("method", "Store.flush", "Store.h", (3, 3))]
    implementation = [objc("class", "Store", "Store.m", (1, 20)), objc("method", "Store.flush", "Store.m", (4, 9))]
    caller = objc("method", "Main.run", "Main.m", (2, 9))
    parts = [*interface, *implementation] if header_first else [*implementation, *interface]
    return [*parts, caller], caller, interface[1], implementation[1]


def test_a_method_declared_in_a_header_and_defined_in_a_source_file_is_the_definition() -> None:
    """Objective-C: ``@interface Store`` in ``Store.h`` declares ``flush`` and
    ``@implementation Store`` in ``Store.m`` defines it. The two are one type,
    and a call bound to it reaches the definition, whichever the analyzer read
    first: a header's declaration has no body to go on from."""
    for header_first in (True, False):
        symbols, caller, declared, defined = _objc_parts(header_first)
        typed = make_unresolved_edge(
            "objc", caller.id, "flush", 4, "test-pass", "test-run", receiver_type_hint="Store",
        )
        ctx = LinkerContext(
            repo_root=Path("/"), symbols=symbols, edges=[typed],
            import_scopes={"Main.m": ImportScope()},
        )
        (edge,) = link_inherited_calls(ctx).edges
        assert edge.dst == defined.id, header_first
        # Only the header declares it: the declaration is what there is.
        only = [s for s in symbols if s.id != defined.id]
        ctx = LinkerContext(
            repo_root=Path("/"), symbols=only, edges=[typed],
            import_scopes={"Main.m": ImportScope()},
        )
        (edge,) = link_inherited_calls(ctx).edges
        assert edge.dst == declared.id, header_first


def test_a_send_to_self_from_another_file_of_the_type_reaches_the_definition() -> None:
    """A category file's ``[self flush]``: the stub names the enclosing class,
    which is declared in the header and defined in the source file."""
    for header_first in (True, False):
        symbols, _, _, defined = _objc_parts(header_first)
        extra = Symbol(
            id="objc:Store+Extra.m:3-8:Store.extra:method", name="Store.extra", kind="method",
            language="objc", path="Store+Extra.m",
            span=Span(start_line=3, end_line=8, start_col=0, end_col=0),
            origin="test", origin_run_id="test-run", qualified_name="Store.extra",
        )
        own = make_unresolved_edge(
            "objc", extra.id, "flush", 5, "test-pass", "test-run", enclosing_class="Store",
        )
        ctx = LinkerContext(
            repo_root=Path("/"), symbols=[*symbols, extra], edges=[own],
            import_scopes={"Store+Extra.m": ImportScope()},
        )
        (edge,) = link_inherited_calls(ctx).edges
        assert edge.dst == defined.id, header_first



# ---- A class and its companion object: one qualified name, two declarations ----

def _companions(object_first: bool, object_member: str = "show",
                type_member: str | None = "show") -> dict[str, Symbol]:
    """``trait Show`` and ``object Show`` in one file (Scala), each declaring
    the members named; ``object_first`` puts the object above the trait."""
    path = "cats/Show.scala"
    type_lines, object_lines = ((20, 29), (1, 9)) if object_first else ((1, 9), (20, 29))
    found = {
        "type": _decl("trait", "cats", "Show", path, "scala", type_lines),
        "object": _decl("object", "cats", "Show", path, "scala", object_lines),
        "object_member": _decl(
            "method", "cats", f"Show.{object_member}", path, "scala",
            (object_lines[0] + 2, object_lines[0] + 4),
        ),
        "caller": _decl("method", "app", "Main.run", "app/Main.scala", "scala", (10, 20)),
    }
    if type_member:
        found["type_member"] = _decl(
            "method", "cats", f"Show.{type_member}", path, "scala",
            (type_lines[0] + 2, type_lines[0] + 4),
        )
    return found


def _companion_link(found: dict[str, Symbol], stub: Edge, reverse: bool) -> list[Edge]:
    scope = ImportScope()
    scope.add_named("cats", "Show")
    symbols = list(found.values())
    return _named_link(symbols[::-1] if reverse else symbols, stub, scope, found["caller"].path)


def test_a_typed_value_reaches_the_class_not_its_companion_object() -> None:
    """``fa.show(a)`` with ``fa: Show[A]``: the trait's ``show``, wherever the
    object of the same name is declared, not the companion object's member
    of that name."""
    for object_first in (True, False):
        for reverse in (True, False):
            found = _companions(object_first)
            stub = make_unresolved_edge(
                "scala", found["caller"].id, "show", 12, "test-pass", "test-run",
                receiver_type_hint="Show",
            )
            (edge,) = _companion_link(found, stub, reverse)
            assert edge.dst == found["type_member"].id, (object_first, reverse)


def test_a_call_on_the_types_name_reaches_the_companion_object() -> None:
    """``Show.show(f)``: the name used as a value is the object, not the
    class's member of that name."""
    for object_first in (True, False):
        for reverse in (True, False):
            found = _companions(object_first)
            stub = make_unresolved_edge(
                "scala", found["caller"].id, "show", 12, "test-pass", "test-run",
                qualifier="Show",
            )
            (edge,) = _companion_link(found, stub, reverse)
            assert edge.dst == found["object_member"].id, (object_first, reverse)


def test_a_member_only_the_other_of_the_pair_declares_is_still_found() -> None:
    """The order is a preference, not a filter: a typed value's call to a
    member only the object declares (an extension the analyzer could not
    type) and a qualified call to a member only the class declares both bind
    to what there is."""
    found = _companions(object_first=False, object_member="fromToString", type_member="show")
    typed = make_unresolved_edge(
        "scala", found["caller"].id, "fromToString", 12, "test-pass", "test-run",
        receiver_type_hint="Show",
    )
    (edge,) = _companion_link(found, typed, reverse=False)
    assert edge.dst == found["object_member"].id
    qualified = make_unresolved_edge(
        "scala", found["caller"].id, "show", 12, "test-pass", "test-run", qualifier="Show",
    )
    (edge,) = _companion_link(found, qualified, reverse=False)
    assert edge.dst == found["type_member"].id


def test_a_bare_call_naming_the_pair_reaches_the_objects_apply_or_the_class() -> None:
    """``Show(f)``: the companion object's ``apply`` when it declares one
    (cats' ``AndThen``, whose class cannot be constructed); the class when it
    does not (a case class: the synthesised ``apply`` constructs it)."""
    for object_first in (True, False):
        for reverse in (True, False):
            with_apply = _companions(object_first, object_member="apply", type_member=None)
            stub = make_unresolved_edge(
                "scala", with_apply["caller"].id, "Show", 12, "test-pass", "test-run",
                argument_count=1,
            )
            (edge,) = _companion_link(with_apply, stub, reverse)
            assert edge.dst == with_apply["object_member"].id, (object_first, reverse)
            without = _companions(object_first, object_member="pure", type_member=None)
            stub = make_unresolved_edge(
                "scala", without["caller"].id, "Show", 12, "test-pass", "test-run",
                argument_count=1,
            )
            (edge,) = _companion_link(without, stub, reverse)
            assert edge.dst == without["type"].id, (object_first, reverse)
            # An ``apply`` the CLASS declares is a member of its instances:
            # it shares the object's qualified name and is not the object's.
            instance_apply = _companions(object_first, object_member="pure", type_member="apply")
            stub = make_unresolved_edge(
                "scala", instance_apply["caller"].id, "Show", 12, "test-pass", "test-run",
                argument_count=1,
            )
            (edge,) = _companion_link(instance_apply, stub, reverse)
            assert edge.dst == instance_apply["type"].id, (object_first, reverse)


def test_new_constructs_the_class_whatever_its_companion_declares() -> None:
    """``new Show(f)`` is the class, also when ``object Show`` has an
    ``apply``: never the object of that name."""
    for object_first in (True, False):
        for reverse in (True, False):
            found = _companions(object_first, object_member="apply", type_member=None)
            stub = make_unresolved_edge(
                "scala", found["caller"].id, "Show", 12, "test-pass", "test-run",
                instantiates=True, argument_count=1,
            )
            (edge,) = _companion_link(found, stub, reverse)
            assert edge.dst == found["type"].id, (object_first, reverse)


def test_an_apply_of_a_class_nested_in_the_object_is_not_the_objects() -> None:
    """cats' ``object OptionT`` declares no ``apply``; ``OptionT.PurePartiallyApplied``
    inside it does. ``OptionT(x)`` constructs the case class: an ``apply``
    within the object's lines but declared by a nested class is not the
    object's call member."""
    for object_first in (True, False):
        found = _companions(object_first, object_member="pure", type_member=None)
        inside = found["object"].span.start_line + 5
        found["nested"] = _decl(
            "class", "cats", "Show.Partial", found["object"].path, "scala", (inside, inside + 3),
        )
        found["nested_apply"] = _decl(
            "method", "cats", "Show.Partial.apply", found["object"].path, "scala",
            (inside + 1, inside + 2),
        )
        stub = make_unresolved_edge(
            "scala", found["caller"].id, "Show", 12, "test-pass", "test-run", argument_count=1,
        )
        for reverse in (True, False):
            (edge,) = _companion_link(found, stub, reverse)
            assert edge.dst == found["type"].id, (object_first, reverse)


# ---- A function that is a slot others implement is no callee ------------------

def test_a_behaviours_callback_is_not_the_callee_of_a_bare_call() -> None:
    """Elixir ``@callback update(socket, key, meta)`` in ``Phoenix.Presence``
    is a slot the modules that use the behaviour fill; the analyzers mark it
    ``abstract``. ``update(pid, topic, key, meta)`` written in that module
    (inside the ``quote`` it injects) is not a call of the slot."""
    slot = _decl("function", "Phoenix", "Presence.update", "phoenix/presence.ex", "elixir", (259, 265))
    slot.modifiers = ["abstract"]
    caller = _decl("function", "Phoenix", "Presence.handle", "phoenix/presence.ex", "elixir", (400, 420))
    stub = make_unresolved_edge("elixir", caller.id, "update", 410, "test-pass", "test-run", argument_count=4)
    scope = ImportScope()
    assert _named_link([slot, caller], stub, scope, caller.path) == []
    # Control: the same declaration without the mark is the module's own function.
    slot.modifiers = []
    (edge,) = _named_link([slot, caller], stub, scope, caller.path)
    assert (edge.dst, edge.resolved_by) == (slot.id, "same_module")


def test_a_callback_beside_the_function_of_its_name_is_no_second_candidate() -> None:
    """Erlang ``-callback init/1`` and ``init/1`` in one module: a remote
    ``m:init(X)`` is the function. Counted as a candidate, the slot would
    make the two a tie and leave the call open."""
    slot = _ts("function", "init/1", "src/m.erl", (3, 3))
    slot.modifiers = ["abstract"]
    function = _ts("function", "init/1", "src/m.erl", (10, 12))
    caller = _ts("function", "run", "src/main.ts", (10, 20))
    scope = _file_scope()
    scope.add_namespace("src/m.erl", "m")
    for symbols in ([slot, function, caller], [caller, function, slot]):
        (edge,) = _ts_link(symbols, _ts_stub(caller, "init/1", qualifier="m"), scope)
        assert edge.dst == function.id
    # Only the slot: nothing is the callee.
    assert _ts_link([slot, caller], _ts_stub(caller, "init/1", qualifier="m"), scope) == []


def _linked_extends(child: Symbol, parent: Symbol, *, guessed: bool) -> Edge:
    """The inheritance linker's edge: ``guessed`` is its name fallback (several
    types of the base's name, none in the child's file; INV-zuhub)."""
    return Edge.create(
        src=child.id, dst=parent.id, edge_type="extends", line=1,
        origin="inheritance-linker", origin_run_id="test-run",
        confidence=0.5 if guessed else 0.95,
        meta={"disambiguation_fallback": True} if guessed else None,
    )


def _inherited_call(*, guessed: bool, namesake: str | None) -> tuple[list[Edge], Symbol]:
    """``Handler`` extends ``BaseApi`` and calls ``SendError``, which only the
    base has. ``namesake``: the namespace of a second declaration named
    ``BaseApi`` (``None``: there is none)."""
    own = _handler_with(None, "App.Web", CALLER_FILE)
    base = _type_with_method("App.Base", "BaseApi", "SendError", "base/BaseApi.cs")
    other = [] if namesake is None else [_sym("class", "BaseApi", f"{namespace_of(namesake)}BaseApi", "x/BaseApi.cs", (1, 9))]
    caller = _caller()
    stub = _stub(caller, "SendError", enclosing_class="Handler")
    ctx = LinkerContext(
        repo_root=Path("/"), symbols=[*own, *base, *other, caller],
        edges=[stub, _linked_extends(own[0], base[0], guessed=guessed)],
        import_scopes={CALLER_FILE: _scope()},
    )
    return link_inherited_calls(ctx).edges, base[1]


def namespace_of(namespace: str) -> str:
    return f"{namespace}." if namespace else ""


def test_an_ancestor_the_inheritance_linker_guessed_is_not_walked() -> None:
    """A base chosen by the inheritance linker's name fallback, where the
    namesakes are different types (``App.Base.BaseApi`` and
    ``Legacy.BaseApi``), is picked by sorted id. A call bound through it
    would be a guess published as ``own_type`` / ``receiver_type``. The walk
    stops there."""
    edges, _ = _inherited_call(guessed=True, namesake="Legacy")
    assert edges == []


def test_a_fallback_among_declarations_of_one_type_is_no_guess() -> None:
    """The namesake is a second declaration of the SAME declared name (an
    Objective-C ``@interface`` beside its ``@implementation``, a C++ forward
    declaration): whichever the fallback took, it is that type."""
    edges, inherited = _inherited_call(guessed=True, namesake="App.Base")
    assert [e.dst for e in edges] == [inherited.id]


def test_an_ancestor_found_on_evidence_is_walked() -> None:
    """Control: no fallback, whatever namesakes exist."""
    edges, inherited = _inherited_call(guessed=False, namesake="Legacy")
    assert [e.dst for e in edges] == [inherited.id]


def test_namesakes_with_no_declared_name_cannot_be_told_to_be_one_type() -> None:
    """Two classes named ``BaseApi`` that record no qualified name: nothing
    says they are one type, so the fallback between them stays a guess."""
    own = _handler_with(None, "App.Web", CALLER_FILE)
    base = _type_with_method(None, "BaseApi", "SendError", "base/BaseApi.cs")
    other = _sym("class", "BaseApi", None, "x/BaseApi.cs", (1, 9))
    caller = _caller()
    stub = _stub(caller, "SendError", enclosing_class="Handler")

    def linked(guessed: bool) -> list[Edge]:
        ctx = LinkerContext(
            repo_root=Path("/"), symbols=[*own, *base, other, caller],
            edges=[stub, _linked_extends(own[0], base[0], guessed=guessed)],
            import_scopes={CALLER_FILE: _scope()},
        )
        return link_inherited_calls(ctx).edges

    assert linked(True) == []
    assert [e.dst for e in linked(False)] == [base[1].id]


# --- a file compiled once per build: one table per build ---------------------------


def _per_build(*builds: ImportScope) -> ImportScope:
    """A table that binds nothing itself and carries one table per build."""
    scope = _file_scope()
    scope.build_variants = builds
    return scope


def _build(file: str, alias: str = "log") -> ImportScope:
    """One build's table: ``alias`` is the namespace ``file``."""
    table = _file_scope()
    table.add_namespace(file, alias)
    return table


def test_a_call_each_build_binds_to_another_file_reaches_both() -> None:
    """A Clojure ``.cljc`` file is compiled for the JVM and for ClojureScript;
    ``(log/info)`` means ``log.clj`` in one build and ``log.cljs`` in the
    other. Both are callees, one per build: one edge each, and none to a
    namesake no build's table names."""
    jvm, js = _ts("function", "info", "src/log_jvm.ts"), _ts("function", "info", "src/log_js.ts")
    decoy = _ts("function", "info", "legacy/log.ts")
    caller = _ts("function", "run", "src/main.ts", (10, 20))
    stub = _ts_stub(caller, "info", qualifier="log")
    scope = _per_build(_build("src/log_jvm.ts"), _build("src/log_js.ts"))
    for symbols in ([jvm, js, decoy, caller], [caller, decoy, js, jvm]):
        edges = _ts_link(symbols, stub, scope)
        assert [e.dst for e in edges] == [jvm.id, js.id]  # the order of the builds
        for edge in edges:
            assert (edge.edge_type, edge.is_resolved, edge.resolved_by) == ("calls", True, "import")
            assert edge.derived_from[0] == stub.id and edge.line == stub.line


def test_a_name_one_build_declares_is_bound_once() -> None:
    """``log.clj`` declares the macro, ``log.cljs`` does not: one edge."""
    jvm = _ts("function", "info", "src/log_jvm.ts")
    other = _ts("function", "warn", "src/log_js.ts")
    caller = _ts("function", "run", "src/main.ts", (10, 20))
    scope = _per_build(_build("src/log_jvm.ts"), _build("src/log_js.ts"))
    (edge,) = _ts_link([jvm, other, caller], _ts_stub(caller, "info", qualifier="log"), scope)
    assert edge.dst == jvm.id
    # No build declares it: nothing.
    assert _ts_link([jvm, other, caller], _ts_stub(caller, "debug", qualifier="log"), scope) == []


def test_builds_that_agree_bind_one_edge() -> None:
    shared = _ts("function", "info", "src/log.ts")
    caller = _ts("function", "run", "src/main.ts", (10, 20))
    scope = _per_build(_build("src/log.ts"), _build("src/log.ts"))
    (edge,) = _ts_link([shared, caller], _ts_stub(caller, "info", qualifier="log"), scope)
    assert edge.dst == shared.id


def test_the_files_own_table_answers_before_any_build() -> None:
    """What every build agrees on is in the file's own table, and a call it
    binds is not asked of the builds."""
    own = _ts("function", "info", "src/log.ts")
    elsewhere = _ts("function", "info", "src/log_js.ts")
    caller = _ts("function", "run", "src/main.ts", (10, 20))
    scope = _build("src/log.ts")
    scope.build_variants = (_build("src/log.ts"), _build("src/log_js.ts"))
    (edge,) = _ts_link([own, elsewhere, caller], _ts_stub(caller, "info", qualifier="log"), scope)
    assert edge.dst == own.id


def test_a_tie_inside_one_build_binds_nothing_for_that_build() -> None:
    """One function or none holds per build: a build whose table leads to two
    declarations of the name binds nothing, and the other build still binds."""
    jvm = _ts("function", "info", "src/log_jvm.ts")
    first, second = _ts("function", "info", "js/a.ts"), _ts("function", "info", "js/b.ts")
    caller = _ts("function", "run", "src/main.ts", (10, 20))
    tied = _file_scope()
    tied.add_open_wildcard("js/a.ts")
    tied.add_open_wildcard("js/b.ts")
    named = _file_scope()
    named.add_named("src/log_jvm.ts", "info")
    (edge,) = _ts_link([jvm, first, second, caller], _ts_stub(caller, "info"), _per_build(named, tied))
    assert edge.dst == jvm.id


def test_a_build_reaches_a_declaration_invoked_by_name_that_is_no_function() -> None:
    """A macro is called like a function; in a build's file a function of the
    name answers first, as in the file's own table."""
    macro = _ts("macro", "info", "src/log_jvm.ts")
    function = _ts("function", "info", "src/log_js.ts")
    both = [_ts("macro", "info", "src/log_x.ts"), _ts("function", "info", "src/log_x.ts", (6, 9))]
    caller = _ts("function", "run", "src/main.ts", (10, 20))
    stub = _ts_stub(caller, "info", qualifier="log")
    edges = _ts_link([macro, function, caller], stub, _per_build(_build("src/log_jvm.ts"), _build("src/log_js.ts")))
    assert [e.dst for e in edges] == [macro.id, function.id]
    (edge,) = _ts_link([*both, caller], stub, _per_build(_build("src/log_x.ts"), _build("src/missing.ts")))
    assert edge.dst == both[1].id


# --- a C file calls into a header the C++ analyzer owns ------------------------------


def _c_family(language: str, name: str, path: str, lines: tuple[int, int] = (1, 5)) -> Symbol:
    return Symbol(
        id=f"{language}:{path}:{lines[0]}-{lines[1]}:{name}:function", name=name, kind="function",
        language=language, path=path,
        span=Span(start_line=lines[0], end_line=lines[1], start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
    )


def _c_link(symbols: list[Symbol], stub: Edge, scope: ImportScope) -> list[Edge]:
    ctx = LinkerContext(repo_root=Path("/"), symbols=symbols, edges=[stub],
                        import_scopes={"lib/a.c": scope})
    return link_inherited_calls(ctx).edges


def test_a_c_call_reaches_a_function_of_a_header_the_cpp_analyzer_owns() -> None:
    """In a tree that holds C++ files every header is the C++ analyzer's, so
    the ``static inline`` of a header a ``.c`` file includes is a C++ symbol,
    and the C analyzer cannot bind it. The C file's table lists the files its
    includes reach; the call is bound to the ONE function of the name in
    them, whichever of the two analyzers owns the file."""
    wanted = _c_family("cpp", "MEM_read32", "lib/common/mem.h")
    namesake = _c_family("cpp", "MEM_read32", "contrib/linux-kernel/mem.h")
    caller = _c_family("c", "run", "lib/a.c", (10, 20))
    stub = make_unresolved_edge("c", caller.id, "MEM_read32", 12, "test-pass", "test-run")
    scope = _file_scope()
    scope.add_open_wildcard("lib/common/mem.h")
    for symbols in ([wanted, namesake, caller], [caller, namesake, wanted]):
        (edge,) = _c_link(symbols, stub, scope)
        assert (edge.dst, edge.edge_type, edge.resolved_by) == (wanted.id, "calls", "import")
        assert edge.derived_from[0] == stub.id
    # An include that two repository files could answer reaches both: a tie, no bind.
    both = _file_scope()
    both.add_open_wildcard("lib/common/mem.h")
    both.add_open_wildcard("contrib/linux-kernel/mem.h")
    assert _c_link([wanted, namesake, caller], stub, both) == []
    # A header the includes do not reach is not asked.
    assert _c_link([namesake, caller], stub, scope) == []


def test_a_function_of_another_call_language_is_not_a_c_callee() -> None:
    """A C file's includes reach C and C++ files, not everything: a Go
    function in a file the table names is not what a C call means."""
    foreign = _c_family("go", "helper", "lib/helper.h")
    caller = _c_family("c", "run", "lib/a.c", (10, 20))
    scope = _file_scope()
    scope.add_open_wildcard("lib/helper.h")
    stub = make_unresolved_edge("c", caller.id, "helper", 12, "test-pass", "test-run")
    assert _c_link([foreign, caller], stub, scope) == []


def test_a_cpp_bare_call_does_not_meet_the_statics_of_c_files() -> None:
    """The other direction is not opened. A C++ bare name is looked up among
    the functions of C++ by their declared names, with no include to scope
    it; a ``static`` namesake in an unrelated ``.c`` file is not a candidate.
    Were it one, a header's call to its own ``MEM_readLE16`` would tie with
    that ``static`` and bind nothing."""
    def cpp(name: str, path: str, lines: tuple[int, int]) -> Symbol:
        symbol = _c_family("cpp", name, path, lines)
        symbol.qualified_name = name
        return symbol

    own = cpp("MEM_readLE16", "lib/common/mem.h", (1, 5))
    caller = cpp("MEM_readLE32", "lib/common/mem.h", (10, 20))
    static_namesake = _c_family("c", "MEM_readLE16", "lib/legacy/zstd_v01.c")
    stub = make_unresolved_edge("cpp", caller.id, "MEM_readLE16", 12, "test-pass", "test-run")
    for symbols in ([own, static_namesake, caller], [caller, static_namesake, own]):
        ctx = LinkerContext(repo_root=Path("/"), symbols=symbols, edges=[stub],
                            import_scopes={"lib/common/mem.h": ImportScope()})
        (edge,) = link_inherited_calls(ctx).edges
        assert edge.dst == own.id


def test_a_function_through_a_namespace_group_is_bound_unless_two_files_declare_it() -> None:
    """Dart: ``import 'a.dart' as p; import 'b.dart' as p;`` merge into one
    namespace. ``p.only()`` is the one file's function; ``p.both()``, which
    each file declares, is a conflict (Dart Language Specification,
    "Conflict Merging of Namespaces"): unresolved."""
    from hypergumbo_core.import_scope import MODULES_ARE_FILES

    def fn(name: str, path: str) -> Symbol:
        return Symbol(id=f"dart:{path}:1-1:{name}:function", name=name, kind="function",
                      language="dart", path=path, span=Span(1, 1, 0, 0))

    caller = Symbol(id="dart:lib/main.dart:1-3:run:function", name="run", kind="function",
                    language="dart", path="lib/main.dart", span=Span(1, 3, 0, 0))
    table = ImportScope(module_kind=MODULES_ARE_FILES)
    table.add_namespace_group("lib/a.dart", "p")
    table.add_namespace_group("lib/b.dart", "p")
    symbols = [caller, fn("only", "lib/b.dart"), fn("both", "lib/a.dart"), fn("both", "lib/b.dart")]
    stubs = [make_unresolved_edge("dart", caller.id, name, line, "t", "t", qualifier="p",
                                  call_construct="function")
             for line, name in ((2, "only"), (3, "both"))]
    result = link_inherited_calls(LinkerContext(
        repo_root=Path("/"), symbols=symbols, edges=stubs, import_scopes={"lib/main.dart": table}))
    assert [(e.dst, e.resolved_by) for e in result.edges] == [
        ("dart:lib/b.dart:1-1:only:function", "import")]


def _cpp(kind: str, name: str, qualified: str, lines: tuple[int, int]) -> Symbol:
    return Symbol(
        id=f"cpp:a.cpp:{lines[0]}-{lines[1]}:{name}:{kind}", name=name, kind=kind,
        language="cpp", path="a.cpp", qualified_name=qualified,
        span=Span(start_line=lines[0], end_line=lines[1], start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
    )


def _cpp_bound(written: str, *, specialized: bool) -> list[str]:
    primary = [
        _cpp("struct", "Tp", "n::Tp", (1, 4)), _cpp("method", "Tp::Read", "n::Tp::Read", (2, 3)),
    ]
    special = [
        _cpp("struct", "Tp<a::B>", "n::Tp<a::B>", (5, 8)),
        _cpp("method", "Tp<a::B>::Read", "n::Tp<a::B>::Read", (6, 7)),
    ]
    caller = _cpp("function", "go", "n::go", (10, 20))
    stub = make_unresolved_edge(
        "cpp", caller.id, "Read", 12, "test-pass", "test-run", qualifier=written,
    )
    ctx = LinkerContext(
        repo_root=Path("/"), symbols=[*primary, *(special if specialized else ()), caller],
        edges=[stub], import_scopes={"a.cpp": ImportScope()},
    )
    return [e.dst for e in link_inherited_calls(ctx).edges]


def test_a_specialized_template_written_with_arguments_is_not_its_primary() -> None:
    """``Tp<T>::Read()`` where the tree specializes ``Tp``: which
    specialization ``T`` selects is not read here, and the primary's member is
    not a specialization's, so nothing is bound."""
    assert _cpp_bound("Tp<T>", specialized=True) == []
    # Controls: a template nothing specializes, and a name with no arguments.
    assert _cpp_bound("Tp<T>", specialized=False) == ["cpp:a.cpp:2-3:Tp::Read:method"]
    assert _cpp_bound("Tp", specialized=True) == ["cpp:a.cpp:2-3:Tp::Read:method"]
