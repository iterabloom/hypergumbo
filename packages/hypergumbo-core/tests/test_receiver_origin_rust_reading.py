# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/inherited_calls.py
"""How the shared pass reads a Rust callee's declared return type.

A receiver stated by where it came from (``receiver_origin``) is typed from
the declared return type of the callee the producing call reaches
(``Symbol.meta["return_type"]``, written as the source writes it). Rust
writes types its own way, and the owner's ruling for Rust is narrow: a
receiver is typed only from a return type that names the type DIRECTLY, or
``Self``. So the reading is keyed on the callee's language:

* a reference (``&T``, ``&mut T``, ``&'a T``, ``&'a mut T``) is ``T``: a
  method call auto-dereferences it;
* a ``::`` path is the dotted name the lookup reads (``crate::a::Foo``), found
  only where the callee's file binds the path;
* ``Self`` is the type the callee's ``impl`` is for, the owner its name
  records (``SearcherBuilder::me``); a trait's ``Self`` is whatever type
  implements it, and types nothing;
* a type written with type arguments (``InsertStatement<T, U::Values, Op>``)
  is direct: its head names the type;
* everything else types nothing: a wrapper (``Result``, ``Option``, ``Box``;
  nothing is unwrapped), ``impl Trait``, ``dyn Trait``, a tuple, a slice, an
  associated type.

A generic parameter (``fn get<T>() -> T``, ``impl<Conn> Pool<Conn> { fn
get(&self) -> &Conn }``) types nothing only while the repository declares no
type of its name: no registered meta key states the type parameters in scope
for a callable, so the reader cannot tell one from a type
(``test_a_generic_parameter_types_nothing``, a strict xfail naming the
limit).

A callee of any other language is read exactly as before: the last class
pins that ``Self``, ``&`` and ``::`` mean nothing there.

Every test drives ``link_inherited_calls`` with hand-built Rust-shaped
symbols, tables and stubs; no analyzer is involved. Each asserts the bind
(reach) and has a control that differs by the one thing under test.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.analyze.base import make_unresolved_edge
from hypergumbo_core.import_scope import MODULES_ARE_FILES, ImportScope
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers.inherited_calls import _rust_return_type, link_inherited_calls
from hypergumbo_core.linkers.registry import LinkerContext, LinkerResult
from hypergumbo_core.receiver_origin import call_origin

SEARCHER_RS = "src/searcher.rs"
A_RS = "src/a.rs"
APP_RS = "src/app.rs"


def _sym(kind: str, name: str, path: str, line: int, *, language: str = "rust",
         return_type: str | None = None) -> Symbol:
    return Symbol(
        id=f"{language}:{path}:{line}-{line}:{name.replace('::', '..')}:{kind}",
        name=name, kind=kind, language=language, path=path, qualified_name=name,
        span=Span(start_line=line, end_line=line + (20 if kind != "method" else 0),
                  start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
        meta={"return_type": return_type} if return_type is not None else None,
    )


BUILDER = _sym("struct", "SearcherBuilder", SEARCHER_RS, 1)
SEARCHER = _sym("struct", "Searcher", SEARCHER_RS, 100)
SEARCH = _sym("method", "Searcher::search", SEARCHER_RS, 101)
STATEMENT = _sym("struct", "InsertStatement", SEARCHER_RS, 200)
EXECUTE = _sym("method", "InsertStatement::execute", SEARCHER_RS, 201)
MAKE = _sym("trait", "Make", SEARCHER_RS, 300)
MAKE_SELF = _sym("method", "Make::make", SEARCHER_RS, 301, return_type="Self")
MAKE_SEARCH = _sym("method", "Make::search", SEARCHER_RS, 302)
FOO = _sym("struct", "Foo", A_RS, 1)
GO = _sym("method", "Foo::go", A_RS, 2)
RUN = _sym("function", "run", APP_RS, 1)

#: ``SearcherBuilder::<method>`` returning what is written, one per line.
WRITTEN = {
    "line_number": "&mut SearcherBuilder",
    "borrowed": "&'a SearcherBuilder",
    "borrowed_mut": "&'a mut SearcherBuilder",
    "me": "Self",
    "build": "Searcher",
    "with_args": "InsertStatement<T, U::Values, Op>",
    "defaulted": "InsertStatement<T, U>",
    "foo": "crate::a::Foo",
    "tried": "Result<Searcher, Error>",
    "maybe": "Option<Searcher>",
    "boxed": "Box<Searcher>",
    "iterator": "impl Iterator<Item = Searcher>",
    "dynamic": "&dyn Make",
    "pair": "(Searcher, Searcher)",
    "slice": "&[Searcher]",
    "item": "Self::Item",
    "generic": "T",
    "unclosed": "InsertStatement<T",
}
PRODUCERS = {
    name: _sym("method", f"SearcherBuilder::{name}", SEARCHER_RS, 10 + i, return_type=written)
    for i, (name, written) in enumerate(WRITTEN.items())
}
WORLD = [BUILDER, SEARCHER, SEARCH, STATEMENT, EXECUTE, MAKE, MAKE_SELF, MAKE_SEARCH, FOO, GO,
         RUN, *PRODUCERS.values()]


def _scopes(*, crate_a_bound: bool = True) -> dict[str, ImportScope]:
    """The caller imports ``SearcherBuilder`` and ``Make``; the callee's file binds the
    path ``crate::a`` to ``a.rs`` when ``crate_a_bound``."""
    caller = ImportScope(module_kind=MODULES_ARE_FILES)
    caller.add_named(SEARCHER_RS, "SearcherBuilder")
    caller.add_named(SEARCHER_RS, "Make")
    callee_file = ImportScope(module_kind=MODULES_ARE_FILES)
    if crate_a_bound:
        callee_file.add_namespace(A_RS, "crate.a")
    return {APP_RS: caller, SEARCHER_RS: callee_file,
            A_RS: ImportScope(module_kind=MODULES_ARE_FILES)}


def _stub(callee: str, origin: dict[str, Any] | None) -> Edge:
    """``<origin>.<callee>()`` in ``run``."""
    return make_unresolved_edge(
        "rust", RUN.id, callee, 9, "test-pass", "test-run",
        call_construct="method", receiver_origin=origin,
    )


def _on_builder(producer: str) -> dict[str, Any] | None:
    """``builder.<producer>()`` with ``builder: SearcherBuilder``."""
    return call_origin(producer, receiver_type_hint="SearcherBuilder", call_construct="method")


def _link(stubs: list[Edge], scopes: dict[str, ImportScope] | None = None,
          symbols: list[Symbol] | None = None) -> LinkerResult:
    return link_inherited_calls(LinkerContext(
        repo_root=Path("/"), symbols=symbols if symbols is not None else WORLD,
        edges=stubs, import_scopes=scopes if scopes is not None else _scopes(),
    ))


def _bound(producer: str, callee: str, scopes: dict[str, ImportScope] | None = None) -> list[str]:
    return [e.dst for e in _link([_stub(callee, _on_builder(producer))], scopes).edges]


class TestDirectTypes:
    """The written type names the type: the receiver is typed and the call binds."""

    @pytest.mark.parametrize("producer", ["line_number", "borrowed", "borrowed_mut"])
    def test_a_reference_is_its_referent(self, producer: str) -> None:
        # ``builder.line_number(true).build()``: ``line_number`` returns
        # ``&mut SearcherBuilder``, which declares ``build``.
        assert _bound(producer, "build") == [PRODUCERS["build"].id]

    def test_a_plain_type(self) -> None:
        assert _bound("build", "search") == [SEARCH.id]

    def test_a_chain_of_two_links(self) -> None:
        """``builder.line_number(true).build().search()``."""
        origin = call_origin("build", call_construct="method", receiver=_on_builder("line_number"))
        assert [e.dst for e in _link([_stub("search", origin)]).edges] == [SEARCH.id]

    def test_the_control_a_type_that_lacks_the_member_binds_nothing(self) -> None:
        assert _bound("build", "go") == []

    @pytest.mark.parametrize("producer", ["with_args", "defaulted"])
    def test_a_type_written_with_type_arguments_is_direct(self, producer: str) -> None:
        """``values(..) -> InsertStatement<T, U::Values, Op>``; ``defaulted``
        writes two arguments of a type that, in diesel, declares four with
        defaults. Rust records no ``type_arity`` for a type, so the arity of
        what is written filters nothing and the name finds the type."""
        assert _bound(producer, "execute") == [EXECUTE.id]


class TestSelf:
    def test_self_is_the_type_the_impl_is_for(self) -> None:
        assert _bound("me", "build") == [PRODUCERS["build"].id]

    def test_a_traits_self_types_nothing(self) -> None:
        """``Make::make`` returns ``Self``: the type implementing ``Make``,
        which the declaration does not say. The trait declares ``search``,
        so typing the receiver as ``Make`` would bind it; nothing does."""
        origin = call_origin("make", receiver_type_hint="Make", call_construct="method")
        assert [e.dst for e in _link([_stub("search", origin)]).edges] == []
        # Reach: the producing call itself resolves to the trait's ``make``.
        producing = make_unresolved_edge(
            "rust", RUN.id, "make", 9, "t", "t", call_construct="method",
            receiver_type_hint="Make",
        )
        assert [e.dst for e in _link([producing]).edges] == [MAKE_SELF.id]

    def test_self_on_a_free_function_reads_nothing(self) -> None:
        free = _sym("function", "make", APP_RS, 40, return_type="Self")
        assert _rust_return_type(free) is None
        assert _rust_return_type(PRODUCERS["me"]) == ("SearcherBuilder", True)

    def test_self_with_no_table_at_the_callee_types_nothing(self) -> None:
        """Visibility cannot say which type the owner's name means, so whether
        it is a trait cannot be told: refused, where a written name would be
        looked up by name."""
        scopes = _scopes()
        del scopes[SEARCHER_RS]
        assert _bound("me", "build", scopes) == []
        assert _bound("line_number", "build", scopes) == [PRODUCERS["build"].id]


class TestPaths:
    def test_a_path_the_callees_file_binds_is_followed(self) -> None:
        assert _bound("foo", "go") == [GO.id]

    def test_the_control_an_unbound_path_types_nothing(self) -> None:
        assert _bound("foo", "go", _scopes(crate_a_bound=False)) == []


class TestNothingElse:
    @pytest.mark.parametrize("producer", [
        "tried", "maybe", "boxed", "iterator", "dynamic", "pair", "slice", "item", "unclosed",
    ])
    def test_a_wrapper_or_an_indirect_type_types_nothing(self, producer: str) -> None:
        # ``search`` is declared by ``Searcher`` and by the trait ``Make``,
        # which these write inside a wrapper, a reference to a trait object, a
        # tuple, a slice.
        assert _bound(producer, "search") == []

    @pytest.mark.xfail(strict=True, reason=(
        "LIMIT: no registered meta key states the type parameters in scope for "
        "a callable (its own and its impl's), so a return type naming one is "
        "looked up as the repository type of that name"
    ))
    @pytest.mark.parametrize(("producer", "written", "named"), [
        ("own", "T", "T"),          # fn own<T: Default>(&self) -> T
        ("impls", "&Conn", "Conn"),  # impl<Conn> Pool<Conn> { fn impls(&self) -> &Conn }
    ])
    def test_a_generic_parameter_types_nothing(
        self, producer: str, written: str, named: str,
    ) -> None:
        """The repository declares a type named like the parameter, with a
        ``search``: the parameter is not that type, and nothing binds."""
        namesake = _sym("struct", named, SEARCHER_RS, 400)
        its_search = _sym("method", f"{named}::search", SEARCHER_RS, 401)
        producing = _sym("method", f"SearcherBuilder::{producer}", SEARCHER_RS, 402,
                         return_type=written)
        world = [*WORLD, namesake, its_search, producing]
        stub = _stub("search", _on_builder(producer))
        assert [e.dst for e in _link([stub], symbols=world).edges] == []

    @pytest.mark.parametrize("producer", [
        "iterator", "dynamic", "pair", "slice", "item", "unclosed",
    ])
    def test_the_reader_reads_no_name_in_these(self, producer: str) -> None:
        assert _rust_return_type(PRODUCERS[producer]) is None

    @pytest.mark.parametrize(("producer", "read"), [
        ("tried", "Result<Searcher, Error>"), ("boxed", "Box<Searcher>"), ("generic", "T"),
    ])
    def test_a_wrapper_is_read_as_the_wrapper_never_its_argument(
        self, producer: str, read: str,
    ) -> None:
        """No unwrapping: ``Result<Searcher, E>`` names ``Result``, which no
        declaration of the repository answers from the callee's place."""
        assert _rust_return_type(PRODUCERS[producer]) == (read, False)

    def test_no_return_type_and_a_value_that_is_not_a_string(self) -> None:
        assert _rust_return_type(SEARCH) is None
        odd = _sym("method", "SearcherBuilder::odd", SEARCHER_RS, 90)
        odd.meta = {"return_type": ["Searcher"]}
        assert _rust_return_type(odd) is None


class TestOtherLanguagesUnchanged:
    """A Kotlin callee writing what Rust writes is read by the dotted reader,
    as before: ``Self`` names a type called ``Self``, and a reference or a
    ``::`` path names nothing."""

    def _kotlin_world(self, written: str) -> tuple[list[Symbol], dict[str, ImportScope], Edge]:
        client = _sym("class", "Client", "lib/Client.kt", 1, language="kotlin")
        call = _sym("class", "Call", "lib/Call.kt", 1, language="kotlin")
        execute = _sym("method", "Call.execute", "lib/Call.kt", 2, language="kotlin")
        new_call = _sym("method", "Client.newCall", "lib/Client.kt", 2, language="kotlin",
                        return_type=written)
        own_self = _sym("method", "Client.execute", "lib/Client.kt", 3, language="kotlin")
        run = _sym("function", "run", "app/Main.kt", 1, language="kotlin")
        for s in (client, call, execute, new_call, own_self, run):
            s.qualified_name = f"lib.{s.name}" if s.path.startswith("lib") else "app.run"
        caller = ImportScope(own_namespace="app")
        caller.add_named("lib", "Client")
        scopes = {"app/Main.kt": caller, "lib/Client.kt": ImportScope(own_namespace="lib"),
                  "lib/Call.kt": ImportScope(own_namespace="lib")}
        stub = make_unresolved_edge(
            "kotlin", run.id, "execute", 9, "t", "t", call_construct="method",
            receiver_origin=call_origin("newCall", receiver_type_hint="Client",
                                        call_construct="method"),
        )
        return [client, call, execute, new_call, own_self, run], scopes, stub

    def test_the_dotted_reading_still_types_a_kotlin_receiver(self) -> None:
        symbols, scopes, stub = self._kotlin_world("Call")
        assert [e.dst for e in _link([stub], scopes, symbols).edges] == [symbols[2].id]

    @pytest.mark.parametrize("written", ["Self", "&mut Call", "lib::Call"])
    def test_rusts_spellings_type_nothing_in_kotlin(self, written: str) -> None:
        symbols, scopes, stub = self._kotlin_world(written)
        assert [e.dst for e in _link([stub], scopes, symbols).edges] == []
