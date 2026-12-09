# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/inherited_calls.py
"""A Rust method call binds only a function that takes its receiver.

Rust's method-call syntax ``v.f()`` looks among the functions that take
``self`` (in any form: ``self``, ``&self``, ``&mut self``, ``self: Box<Self>``).
A function in an ``impl`` that takes no ``self`` is an associated function: it
is called by its path, ``Type::f(..)`` or ``Trait::f(..)``, never on a value.
diesel declares ``fn execute(query: Self, conn: &mut C)`` in its
``ExecuteDsl`` impls for ``InsertStatement``; ``insert_into(t).values(v)
.execute(conn)`` runs ``RunQueryDsl::execute(self, conn)``, which takes
``self``, and a pass that binds the call to ``InsertStatement``'s ``execute``
names a function the call cannot run.

The analyzer records an associated function as ``meta["static"]`` (no
implicit ``self`` receiver). Every stage that binds a call written on a value
asks one rule, ``symbol_kinds.runs_on_a_value``: the inherited-calls pass and
the single-holder name step, for a stub that is a method call
(``call_construct == "method"``), take no such member as a candidate, and the
Rust analyzer's own in-file bind asks it too. A path call (``Type::f(..)``,
the stub's ``qualifier``) still binds it (``symbol_kinds.runs_on_the_type``).
The fact has one reader, ``symbol_kinds.takes_no_receiver``, shared with
Swift, whose statement differs (a call on the type runs only type members). Other languages are unchanged: Java and Apex record ``static`` too,
and Java runs a static method called on an instance.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.analyze.base import make_unresolved_edge
from hypergumbo_core.import_scope import MODULES_ARE_FILES, ImportScope
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers.inherited_calls import link_inherited_calls
from hypergumbo_core.linkers.single_holder_name import link_single_holder_name
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_core.receiver_origin import call_origin
from hypergumbo_core.symbol_kinds import (
    runs_on_a_value, runs_on_the_type, takes_no_receiver,
)

STMT_RS = "src/stmt.rs"
APP_RS = "src/app.rs"


def _sym(kind: str, name: str, line: int, *, path: str = STMT_RS, language: str = "rust",
         meta: dict[str, Any] | None = None) -> Symbol:
    return Symbol(
        id=f"{language}:{path}:{line}-{line}:{name.replace('::', '..')}:{kind}",
        name=name, kind=kind, language=language, path=path, qualified_name=name,
        span=Span(start_line=line, end_line=line + (20 if kind != "method" else 0),
                  start_col=0, end_col=0),
        origin="test", origin_run_id="test-run", meta=meta,
    )


STATEMENT = _sym("struct", "InsertStatement", 1)
ASSOCIATED = _sym("method", "InsertStatement::execute", 10, meta={"static": True})
TAKES_SELF = _sym("method", "InsertStatement::execute", 30)
INCOMPLETE = _sym("struct", "Incomplete", 50)
VALUES = _sym("method", "Incomplete::values", 51, meta={"return_type": "InsertStatement<T, U>"})
RUN = _sym("function", "run", 1, path=APP_RS)


def _scopes() -> dict[str, ImportScope]:
    caller = ImportScope(module_kind=MODULES_ARE_FILES)
    caller.add_named(STMT_RS, "InsertStatement")
    caller.add_named(STMT_RS, "Incomplete")
    return {APP_RS: caller, STMT_RS: ImportScope(module_kind=MODULES_ARE_FILES)}


def _bound(stub: Edge, members: list[Symbol], *, language: str = "rust",
           scopes: dict[str, ImportScope] | None = None) -> list[str]:
    world = [STATEMENT, INCOMPLETE, VALUES, RUN, *members] if language == "rust" else members
    result = link_inherited_calls(LinkerContext(
        repo_root=Path("/"), symbols=world, edges=[stub],
        import_scopes=_scopes() if scopes is None else scopes,
    ))
    return [e.dst for e in result.edges if e.edge_type == "calls"]


def _method_call(**hints: Any) -> Edge:
    """``<receiver>.execute(conn)`` in ``run``."""
    return make_unresolved_edge(
        "rust", RUN.id, "execute", 9, "test-pass", "test-run", call_construct="method", **hints,
    )


class TestAMethodCall:
    def test_does_not_bind_an_associated_function(self) -> None:
        assert _bound(_method_call(receiver_type_hint="InsertStatement"), [ASSOCIATED]) == []

    def test_the_control_a_function_taking_self_binds(self) -> None:
        assert _bound(_method_call(receiver_type_hint="InsertStatement"), [TAKES_SELF]) == [
            TAKES_SELF.id,
        ]

    def test_of_two_namesakes_on_the_type_binds_the_one_taking_self(self) -> None:
        """Two impls of the type declare ``execute``; the index keeps one per
        type, so the associated one is set aside before that, in either order."""
        for members in ([TAKES_SELF, ASSOCIATED], [ASSOCIATED, TAKES_SELF]):
            assert _bound(_method_call(receiver_type_hint="InsertStatement"), members) == [
                TAKES_SELF.id,
            ]

    def test_on_a_receiver_stated_by_its_origin(self) -> None:
        """``insert_into(t).values(v).execute(conn)``: the receiver is typed
        ``InsertStatement`` from ``values``' written return type, as in diesel."""
        origin = call_origin("values", receiver_type_hint="Incomplete", call_construct="method")
        assert _bound(_method_call(receiver_origin=origin), [ASSOCIATED]) == []
        assert _bound(_method_call(receiver_origin=origin), [TAKES_SELF]) == [TAKES_SELF.id]


class TestAPathCall:
    def test_binds_an_associated_function(self) -> None:
        """``InsertStatement::execute(q, conn)`` names the function by its path."""
        stub = make_unresolved_edge(
            "rust", RUN.id, "execute", 9, "test-pass", "test-run", qualifier="InsertStatement",
        )
        assert _bound(stub, [ASSOCIATED]) == [ASSOCIATED.id]


class TestOtherLanguagesUnchanged:
    def test_a_java_static_method_called_on_an_instance_still_binds(self) -> None:
        util = _sym("class", "Util", 1, path="src/Util.java", language="java")
        helper = _sym("method", "Util.helper", 2, path="src/Util.java", language="java",
                      meta={"static": True})
        caller = _sym("method", "App.run", 1, path="src/App.java", language="java")
        stub = make_unresolved_edge(
            "java", caller.id, "helper", 3, "test-pass", "test-run",
            call_construct="method", receiver_type_hint="Util",
        )
        assert _bound(stub, [util, helper, caller], language="java", scopes={}) == [helper.id]


class TestTheNameStep:
    """``single_holder_name`` runs after ``inherited_calls``: a method call
    the typed path refused for want of a function taking ``self`` is not
    bound by the name to the associated function either."""

    def _bound(self, stub: Edge, holder: Symbol) -> list[str]:
        scope = ImportScope(module_kind=MODULES_ARE_FILES, library_names_screened=True)
        scope.add_named(STMT_RS, "InsertStatement")
        result = link_single_holder_name(LinkerContext(
            repo_root=Path("/"), symbols=[STATEMENT, RUN, holder], edges=[stub],
            import_scopes={APP_RS: scope, STMT_RS: ImportScope(module_kind=MODULES_ARE_FILES)},
        ))
        return [e.dst for e in result.edges]

    def test_a_method_call_is_not_bound_to_an_associated_function(self) -> None:
        origin = call_origin("values", receiver_type_hint="Incomplete", call_construct="method")
        assert self._bound(_method_call(receiver_origin=origin), ASSOCIATED) == []

    def test_the_control_a_function_taking_self_is_bound(self) -> None:
        origin = call_origin("values", receiver_type_hint="Incomplete", call_construct="method")
        assert self._bound(_method_call(receiver_origin=origin), TAKES_SELF) == [TAKES_SELF.id]

    def test_a_path_call_is_bound_to_an_associated_function(self) -> None:
        stub = make_unresolved_edge(
            "rust", RUN.id, "execute", 9, "test-pass", "test-run", qualifier="InsertStatement",
        )
        assert self._bound(stub, ASSOCIATED) == [ASSOCIATED.id]


class TestTheRule:
    def test_only_a_rust_static_member_is_refused(self) -> None:
        assert runs_on_a_value("rust", {"static": True}) is False
        assert runs_on_a_value("rust", {"static": False}) is True
        assert runs_on_a_value("rust", None) is True
        assert runs_on_a_value("java", {"static": True}) is True

    @pytest.mark.parametrize(("language", "static", "on_a_value", "on_the_type"), [
        # Rust: a method call runs what takes self; a path call runs either.
        ("rust", True, False, True), ("rust", False, True, True),
        # Swift: a call on a value runs instance members, on the type type members.
        ("swift", True, False, True), ("swift", False, True, False),
        # Every other language: both run either.
        ("java", True, True, True), ("java", False, True, True),
    ])
    def test_each_language_s_statement(
        self, language: str, static: bool, on_a_value: bool, on_the_type: bool,
    ) -> None:
        """One reader of ``meta["static"]`` (``takes_no_receiver``), one
        statement per language of what a call on a value and on the type run."""
        meta = {"static": True} if static else {}
        assert takes_no_receiver(meta) is static
        assert runs_on_a_value(language, meta) is on_a_value
        assert runs_on_the_type(language, meta) is on_the_type
