# SPDX-License-Identifier: AGPL-3.0-or-later
"""The last resort of ADR-0064: a call bound by its name when ONE declaration
holds that name, and refused whenever the call's own text points elsewhere."""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.analyze.base import make_unresolved_edge
from hypergumbo_core.import_scope import MODULES_ARE_FILES, ImportScope
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_core.linkers.single_holder_name import link_single_holder_name

CALLER_FILE = "src/main.ts"


def _sym(kind: str, name: str, path: str, lines: tuple[int, int] = (1, 5),
         language: str = "typescript") -> Symbol:
    return Symbol(
        id=f"{language}:{path}:{lines[0]}-{lines[1]}:{name}:{kind}", name=name, kind=kind,
        language=language, path=path,
        span=Span(start_line=lines[0], end_line=lines[1], start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
    )


def _caller(language: str = "typescript", path: str = CALLER_FILE) -> Symbol:
    return _sym("function", "run", path, (10, 20), language)


def _member_call(caller: Symbol, callee: str, **facts: object) -> Edge:
    """``x.callee()``: a call written on a receiver."""
    return make_unresolved_edge(
        caller.language, caller.id, callee, 12, "test-pass", "test-run",
        call_construct="method", **facts,
    )


def _bare_call(caller: Symbol, callee: str) -> Edge:
    """``callee()``: no receiver."""
    return make_unresolved_edge(caller.language, caller.id, callee, 12, "test-pass", "test-run")


def _files() -> ImportScope:
    return ImportScope(module_kind=MODULES_ARE_FILES, library_names_screened=True)


def _link(symbols: list[Symbol], edges: list[Edge], scope: ImportScope | None,
          path: str = CALLER_FILE) -> list[Edge]:
    ctx = LinkerContext(
        repo_root=Path("/"), symbols=symbols, edges=edges,
        import_scopes={} if scope is None else {path: scope},
    )
    return link_single_holder_name(ctx).edges


def test_a_call_on_an_untyped_receiver_is_bound_to_the_one_holder_of_its_name() -> None:
    holder = _sym("method", "Queue.drain", "src/queue.ts")
    caller = _caller()
    stub = _member_call(caller, "drain")
    (edge,) = _link([holder, caller], [stub], _files())
    assert (edge.src, edge.dst, edge.edge_type, edge.is_resolved) == (caller.id, holder.id, "calls", True)
    assert edge.resolved_by == "name"
    assert edge.confidence == 0.7
    assert edge.derived_from[0] == stub.id


def test_two_holders_of_the_name_bind_nothing() -> None:
    holders = [_sym("method", "Queue.drain", "src/queue.ts"), _sym("method", "Pool.drain", "src/pool.ts")]
    caller = _caller()
    assert _link([*holders, caller], [_member_call(caller, "drain")], _files()) == []


def test_a_file_whose_analyzer_handed_over_no_table_is_left_alone() -> None:
    holder = _sym("method", "Queue.drain", "src/queue.ts")
    caller = _caller()
    assert _link([holder, caller], [_member_call(caller, "drain")], None) == []


def test_a_fact_the_shared_lookup_already_read_refuses_the_name() -> None:
    """The caller named the receiver's type, or its own type: the type lookup
    and the hierarchy walk have answered. A library's ``List<T>.drain`` must
    not become the repository's one ``drain``."""
    holder = _sym("method", "Queue.drain", "src/queue.ts")
    caller = _caller()
    for facts in (
        {"receiver_type_hint": "List<string>"},
        {"enclosing_class": "Main"},
        {"enclosing_class": "Main", "super_receiver": True},
        {"inherited_field_receiver": "queue"},
        {"stdlib_member_name": True},
    ):
        assert _link([holder, caller], [_member_call(caller, "drain", **facts)], _files()) == [], facts


def test_a_qualifier_binds_by_name_only_when_the_files_imports_bind_it_to_the_repository() -> None:
    """``console.log()`` names an owner nothing in the file binds: it is a
    global. ``store.drain()`` with ``import {store} from './store'`` names an
    object of the repository whose type the analyzer could not say."""
    holder = _sym("method", "Queue.drain", "src/queue.ts")
    caller = _caller()
    stub = _member_call(caller, "drain", qualifier="store")
    assert _link([holder, caller], [stub], _files()) == []
    named = _files()
    named.add_named("src/store.ts", "store")
    (edge,) = _link([holder, caller], [stub], named)
    assert edge.dst == holder.id
    namespace = _files()
    namespace.add_namespace("src/index.ts", "store")
    (edge,) = _link([holder, caller], [_member_call(caller, "drain", qualifier="store.inner")], namespace)
    assert edge.dst == holder.id
    # An owner that is itself a module binding names a FUNCTION of it, so
    # the method is not asked for (the cases are pinned further down).
    rooted = _files()
    rooted.add_namespace("src/store.ts", "crate.store")
    assert _link([holder, caller], [_member_call(caller, "drain", qualifier="crate::store")], rooted) == []


def test_a_qualifier_in_a_language_of_declared_names_never_binds_by_name() -> None:
    """C#: a qualifier is a type or a namespace, and the type lookup is the
    whole answer (an alias of the table included)."""
    holder = _sym("method", "Queue.Drain", "Queue.cs", language="csharp")
    caller = _caller("csharp", "Main.cs")
    scope = ImportScope(library_names_screened=True)
    scope.add_named("App", "Queue", alias="Q")
    stub = _member_call(caller, "Drain", qualifier="Q")
    assert _link([holder, caller], [stub], scope, path="Main.cs") == []
    # With no qualifier and no type the same call is bound.
    (edge,) = _link([holder, caller], [_member_call(caller, "Drain")], scope, path="Main.cs")
    assert edge.dst == holder.id


def test_a_bare_call_binds_by_name_only_through_a_binding_of_the_file() -> None:
    """A bare name is lexical, imported or a global. ``describe()`` with no
    binding is a global. ``helper()`` imported from a barrel file that does not
    declare it (a re-export) is a function of the repository: its ORIGINAL
    name, with one holder, is bound."""
    holder = _sym("function", "helper", "src/impl.ts")
    caller = _caller()
    assert _link([holder, caller], [_bare_call(caller, "helper")], _files()) == []
    barrel = _files()
    barrel.add_named("src/index.ts", "helper", alias="h")
    (edge,) = _link([holder, caller], [_bare_call(caller, "h")], barrel)
    assert (edge.dst, edge.resolved_by) == (holder.id, "name")


def test_a_stub_another_linker_resolved_is_not_bound_again() -> None:
    holder = _sym("method", "Queue.drain", "src/queue.ts")
    other = _sym("method", "Base.drain", "src/base.js", language="python")
    caller = _caller()
    stub = _member_call(caller, "drain")
    earlier = Edge.create(
        src=caller.id, dst=other.id, edge_type="calls", line=12, origin="earlier-linker",
        origin_run_id="r", evidence_type="ast_call", is_resolved=True,
        derived_from=[stub.id, other.id], resolved_by="receiver_type",
    )
    assert _link([holder, other, caller], [stub, earlier], _files()) == []



def test_a_stub_stated_as_consumed_is_not_bound_again() -> None:
    holder = _sym("method", "Queue.drain", "src/queue.ts")
    caller = _caller()
    stub = _member_call(caller, "drain")
    stub.meta = {**(stub.meta or {}), "consumed_by": {"earlier-linker": "some:other:target"}}
    assert _link([holder, caller], [stub], _files()) == []

def test_one_edge_per_caller_and_target() -> None:
    holder = _sym("method", "Queue.drain", "src/queue.ts")
    caller = _caller()
    first, second = _member_call(caller, "drain"), _member_call(caller, "drain")
    second.line = 14
    assert len(_link([holder, caller], [first, second], _files())) == 1


def test_holders_are_counted_in_the_callers_language_and_are_callables() -> None:
    """A Python ``drain`` is no holder for a TypeScript call; a field, a
    class or a variable of that name is not something the name step binds.
    JavaScript and TypeScript are one language here, and the caller of a call
    in a component's script can be the component FILE, labelled ``vue``."""
    foreign = _sym("method", "Queue.drain", "queue.py", language="python")
    field = _sym("field", "Queue.drain", "src/q.ts")
    caller = _caller()
    assert _link([foreign, field, caller], [_member_call(caller, "drain")], _files()) == []
    holder = _sym("method", "Pool.drain", "src/pool.js", language="javascript")
    (edge,) = _link([foreign, field, holder, caller], [_member_call(caller, "drain")], _files())
    assert edge.dst == holder.id
    component = _sym("file", "Main.vue", "src/Main.vue", (1, 40), "vue")
    (edge,) = _link([holder, component], [_member_call(component, "drain")], _files(), path="src/Main.vue")
    assert edge.dst == holder.id


def test_edges_that_are_not_open_call_stubs_are_ignored() -> None:
    holder = _sym("method", "Queue.drain", "src/queue.ts")
    caller = _caller()
    imports = Edge.create(
        src=caller.id, dst="typescript:external:0-0:drain:unresolved", edge_type="imports",
        line=1, origin="t", origin_run_id="r", evidence_type="ast_import",
    )
    orphan = _member_call(_sym("function", "gone", "src/gone.ts"), "drain")
    shapeless = Edge.create(
        src=caller.id, dst="drain:unresolved", edge_type="calls", line=3, origin="t",
        origin_run_id="r", evidence_type="ast_call", is_resolved=False,
        meta={"call_construct": "method"},
    )
    assert _link([holder, caller], [imports, orphan, shapeless], _files()) == []


def test_a_holder_is_a_method_for_a_call_on_a_receiver_and_a_function_for_a_bare_call() -> None:
    """``cd.shout()`` on an imported object is not the module-level function
    ``shout``; a bare ``drain()`` is not some class's method ``drain``. And a
    function of the name does not make a second holder for the method."""
    function = _sym("function", "shout", "src/c.ts")
    method = _sym("method", "Queue.drain", "src/queue.ts")
    spare = _sym("function", "drain", "src/drain.ts")
    caller = _caller()
    scope = _files()
    scope.add_named("src/c.ts", "default", alias="cd")
    scope.add_named("src/index.ts", "drain")
    symbols = [function, method, spare, caller]
    assert _link(symbols, [_member_call(caller, "shout", qualifier="cd")], scope) == []
    (edge,) = _link(symbols, [_member_call(caller, "drain")], scope)
    assert edge.dst == method.id
    (edge,) = _link(symbols, [_bare_call(caller, "drain")], scope)
    assert edge.dst == spare.id


def test_a_call_whose_producer_stated_a_module_is_not_bound_by_name() -> None:
    """``require('lib').drain()``: the stub says the callee lives in ``lib``.
    A qualifier the file's table binds to the repository still decides for
    itself, whatever module spelling the stub carries."""
    holder = _sym("method", "Queue.drain", "src/queue.ts")
    caller = _caller()
    stated = make_unresolved_edge(
        "typescript", caller.id, "drain", 12, "test-pass", "test-run",
        module_hint="lib", call_construct="method",
    )
    assert _link([holder, caller], [stated], _files()) == []
    scope = _files()
    scope.add_named("src/store.ts", "store")
    bound = make_unresolved_edge(
        "typescript", caller.id, "drain", 12, "test-pass", "test-run",
        module_hint="./store", call_construct="method", qualifier="store",
    )
    (edge,) = _link([holder, caller], [bound], scope)
    assert edge.dst == holder.id


def test_a_file_whose_analyzer_does_not_screen_library_names_is_left_alone() -> None:
    """C# today: no list of the names the base class library defines, so
    ``task.AsTask()`` on an untyped receiver would be bound to the
    repository's one ``AsTask``. The table says whether the analyzer screens."""
    holder = _sym("method", "Engine.AsTask", "Engine.cs", language="csharp")
    caller = _caller("csharp", "Main.cs")
    stub = _member_call(caller, "AsTask")
    assert _link([holder, caller], [stub], ImportScope(), path="Main.cs") == []
    (edge,) = _link([holder, caller], [stub], ImportScope(library_names_screened=True), path="Main.cs")
    assert edge.dst == holder.id


# --- a stub an earlier pass answered without consuming it ---------------------------


def test_a_second_call_of_an_imported_function_is_not_looked_up_by_name() -> None:
    """``aid(); aid();`` in one caller: the import step binds the first and
    skips the second (one edge per caller and target), leaving its stub open.
    The import leads to a declaration, so the stub is answered: the name is
    not tried, whatever other ``aid`` the repository holds."""
    namesake = _sym("function", "aid", "src/other.ts")
    caller = _caller()
    scope = _files()
    scope.add_named("src/index.ts", "aid")
    barrel = _files()
    barrel.add_reexport("src/impl.ts", "helper", exported_as="aid")
    helper = _sym("function", "helper", "src/impl.ts", (7, 9))
    ctx = LinkerContext(
        repo_root=Path("/"), symbols=[namesake, helper, caller], edges=[_bare_call(caller, "aid")],
        import_scopes={CALLER_FILE: scope, "src/index.ts": barrel},
    )
    # ``aid`` of the barrel is impl's ``helper``; the one function NAMED aid is another.
    assert link_single_holder_name(ctx).edges == []


def test_a_binding_of_a_directory_that_declares_the_function_answers_the_stub() -> None:
    """Go ``log.Print()`` twice in one caller, ``log`` bound to the directory
    ``pkg/log/``: a file of that directory declares ``Print``, so the stub is
    answered and the one METHOD named Print elsewhere is not its callee. A
    directory that does not declare it leaves the name to its one function."""
    function = _sym("function", "Print", "pkg/log/print.go", language="go")
    caller = _caller("go", "cmd/main.go")
    stub = _member_call(caller, "Print", qualifier="log")
    stub.meta.pop("call_construct")
    scope = ImportScope(module_kind=MODULES_ARE_FILES, library_names_screened=True)
    scope.add_namespace("pkg/log/", "log")
    assert _link([function, caller], [stub], scope, path="cmd/main.go") == []
    other = ImportScope(module_kind=MODULES_ARE_FILES, library_names_screened=True)
    other.add_namespace("pkg/logging/", "log")
    (edge,) = _link([function, caller], [stub], other, path="cmd/main.go")
    assert edge.dst == function.id


def test_a_call_through_a_module_binding_asks_for_a_function() -> None:
    """Rust ``diesel::insert_into(..)`` twice in one caller: the qualifier is
    a namespace binding, so the callee is a FUNCTION of that module. When the
    module leads to it the stub is answered; a METHOD of that name elsewhere
    is never the callee. When the module does not lead to it (an inline
    module the table cannot express), the one function of the name is bound."""
    method = _sym("method", "Batch.insert_into", "src/batch.rs", language="rust")
    function = _sym("function", "insert_into", "src/query.rs", language="rust")
    caller = _caller("rust", "src/main.rs")
    scope = _files()
    scope.add_namespace("src/lib.rs", "diesel")
    root = _files()
    root.add_named("src/query.rs", "insert_into")
    stub = _member_call(caller, "insert_into", qualifier="diesel")
    stub.meta.pop("call_construct")
    scopes = {"src/main.rs": scope, "src/lib.rs": root}
    ctx = LinkerContext(repo_root=Path("/"), symbols=[method, function, caller], edges=[stub],
                        import_scopes=scopes)
    assert link_single_holder_name(ctx).edges == []
    ctx = LinkerContext(repo_root=Path("/"), symbols=[method, function, caller], edges=[stub],
                        import_scopes={"src/main.rs": scope})
    (edge,) = link_single_holder_name(ctx).edges
    assert edge.dst == function.id


def _namespaces() -> ImportScope:
    return ImportScope(library_names_screened=True)


def test_a_bare_call_in_a_language_of_declared_names_is_never_bound_by_name() -> None:
    """``import okio.buffer`` names a library's function: the repository's one
    ``buffer`` is not it. An import that names a repository declaration was
    bound by the declared-name rule before this pass."""
    holder = _sym("function", "buffer", "src/Pool.kt", language="kotlin")
    caller = _caller("kotlin", "src/Main.kt")
    table = _namespaces()
    table.add_named("okio", "buffer")
    assert _link([holder, caller], [_bare_call(caller, "buffer")], table, caller.path) == []


def test_a_function_declared_on_a_receiver_holds_its_name_for_a_receiver_call() -> None:
    """A Kotlin extension ``fun Socket.closeQuietly()`` is a function that is
    called on a receiver: alone it is the one holder of the name, beside a
    method of that name it makes two."""
    extension = _sym("function", "closeQuietly", "src/Util.kt", language="kotlin")
    extension.meta = {"extension_receiver": "Socket"}
    plain = _sym("function", "drain", "src/Util.kt", (7, 9), language="kotlin")
    caller = _caller("kotlin", "src/Main.kt")
    (edge,) = _link([extension, plain, caller], [_member_call(caller, "closeQuietly")],
                    _namespaces(), caller.path)
    assert edge.dst == extension.id
    assert _link([extension, plain, caller], [_member_call(caller, "drain")],
                 _namespaces(), caller.path) == []
    method = _sym("method", "Pool.closeQuietly", "src/Pool.kt", language="kotlin")
    assert _link([extension, method, caller], [_member_call(caller, "closeQuietly")],
                 _namespaces(), caller.path) == []


def _made_by(callee: str, **facts: object) -> dict[str, object]:
    from hypergumbo_core.receiver_origin import call_origin
    origin = call_origin(callee, **facts)
    assert origin is not None
    return origin


def test_a_receiver_a_library_s_call_made_is_not_bound_by_name() -> None:
    """``let x = extlib::make(); x.drain()``: the stub says where ``x`` came
    from, a call whose owner nothing in the file binds to the repository. A
    library's value is not an instance of the repository's one ``drain``
    holder (measured on ripgrep: ``env::current_exe().unwrap().parent()``
    was bound to the tree's only ``parent``)."""
    holder = _sym("method", "Queue.drain", "src/queue.ts")
    caller = _caller()
    stub = _member_call(caller, "drain", receiver_origin=_made_by("make", qualifier="extlib"))
    assert _link([holder, caller], [stub], _files()) == []


def test_nor_is_a_value_reached_through_a_chain_that_starts_at_one() -> None:
    """``extlib::make().unwrap().drain()``: the chain's first call is the
    library's, and every later link is a call on what it returned."""
    holder = _sym("method", "Queue.drain", "src/queue.ts")
    caller = _caller()
    first = _made_by("make", qualifier="extlib::sub")
    stub = _member_call(caller, "drain", receiver_origin=_made_by(
        "unwrap", call_construct="method", receiver=first))
    assert _link([holder, caller], [stub], _files()) == []


def test_a_receiver_made_by_a_call_the_files_imports_bind_is_still_tried() -> None:
    """Control: ``store.open().drain()`` with ``import {store} from
    './store'``, or through a module binding (``use crate::db;
    db::open().drain()``): the owner is the repository's, and a call the
    inherited-calls linker could not type is the population this pass is for."""
    holder = _sym("method", "Queue.drain", "src/queue.ts")
    caller = _caller()
    named = _files()
    named.add_named("src/store.ts", "store")
    stub = _member_call(caller, "drain", receiver_origin=_made_by("open", qualifier="store"))
    (edge,) = _link([holder, caller], [stub], named)
    assert edge.dst == holder.id
    namespace = _files()
    namespace.add_namespace("src/db.ts", "crate.db")
    stub = _member_call(caller, "drain", receiver_origin=_made_by("open", qualifier="crate::db"))
    (edge,) = _link([holder, caller], [stub], namespace)
    assert edge.dst == holder.id


def test_an_owner_the_repository_declares_or_a_path_root_is_the_repository_s() -> None:
    """Control: a class of the caller's own file is no import (``const x =
    Factory.create(); x.drain()``), and ``crate::make()`` / ``self.make()``
    begin at the caller's own crate or object."""
    holder = _sym("method", "Queue.drain", "src/queue.ts")
    factory = _sym("class", "Factory", CALLER_FILE, (1, 8))
    caller = _caller()
    stub = _member_call(caller, "drain", receiver_origin=_made_by("create", qualifier="Factory"))
    (edge,) = _link([holder, factory, caller], [stub], _files())
    assert edge.dst == holder.id
    assert _link([holder, caller], [stub], _files()) == [], "with no such class it is a library's"
    # A callable, a field or a library's placeholder of that name owns nothing.
    for kind, name in (("method", "Other.Factory"), ("function", "Factory"), ("field", "Cfg.Factory"),
                       ("external_symbol", "Factory")):
        namesake = _sym(kind, name, "src/other.ts", (30, 31))
        assert _link([holder, namesake, caller], [stub], _files()) == [], kind
    for root in ("crate", "self", "super", "Self", "this", "crate::deep::er"):
        stub = _member_call(caller, "drain", receiver_origin=_made_by("make", qualifier=root))
        (edge,) = _link([holder, caller], [stub], _files())
        assert edge.dst == holder.id, root


def test_a_receiver_made_by_a_call_that_names_no_owner_is_still_tried() -> None:
    """Control: ``let x = make(); x.drain()`` and ``a.b().drain()`` state no
    owner for the producing call; nothing says it leaves the repository."""
    holder = _sym("method", "Queue.drain", "src/queue.ts")
    caller = _caller()
    for origin in (_made_by("make"), _made_by("b", call_construct="method")):
        (edge,) = _link([holder, caller], [_member_call(caller, "drain", receiver_origin=origin)],
                        _files())
        assert edge.dst == holder.id


def test_in_a_language_of_declared_names_the_origin_s_owner_refuses_nothing() -> None:
    """Control: there an owner is a type or a namespace the type lookup
    answers; this rule reads a table whose modules are files."""
    holder = _sym("method", "Queue.Drain", "src/Queue.cs", language="csharp")
    caller = _caller("csharp", "src/Main.cs")
    stub = _member_call(caller, "Drain", receiver_origin=_made_by("Make", qualifier="Factory"))
    (edge,) = _link([holder, caller], [stub],
                    ImportScope(library_names_screened=True), "src/Main.cs")
    assert edge.dst == holder.id
