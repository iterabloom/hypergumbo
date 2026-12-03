# SPDX-License-Identifier: AGPL-3.0-or-later
"""Two linkers that guess at an untyped receiver, and ``receiver_origin``.

* ``method_call_recovery`` (the class-hint guess: "the caller constructs a
  ``Detail``, so an untyped ``.load()`` is ``Detail.load``"): a receiver said
  to be a value of the language (``builtin_value``) is not guessed at. A
  receiver said to be a call's result still is: the inherited-calls linker
  has had it, and a stub it could not type is no better informed than one
  that says nothing. (Measured on okhttp: refusing those lost 885 resolved
  calls, most of them right.)
* ``single_holder_name``: for a ``builtin_value`` receiver a method of a
  repository type is no holder (``"x".load()`` is not ``Detail.load``); an
  extension function, which declares the type it is called on, still is
  (``"x".toHttpUrl()``). A ``call`` origin is left as it was.

Each test asserts the bind on the stub without the key first.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from hypergumbo_core.analyze.base import make_unresolved_edge
from hypergumbo_core.import_scope import ImportScope
from hypergumbo_core.ir import Edge, Span, Symbol, deduplicate_edges
from hypergumbo_core.linkers.method_call_recovery import link_method_call_recovery
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_core.linkers.single_holder_name import link_single_holder_name
from hypergumbo_core.receiver_origin import (
    RECEIVER_ORIGIN_KEY,
    builtin_value_origin,
    call_origin,
)


def _sym(kind: str, name: str, path: str, lines: tuple[int, int], qualified: str) -> Symbol:
    return Symbol(
        id=f"kotlin:{path}:{lines[0]}-{lines[1]}:{name}:{kind}", name=name, kind=kind,
        language="kotlin", path=path, qualified_name=qualified,
        span=Span(start_line=lines[0], end_line=lines[1], start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
    )


CALLER = _sym("function", "show", "app/Main.kt", (1, 20), "app.show")
DETAIL = _sym("class", "Detail", "app/Detail.kt", (1, 30), "app.Detail")
LOAD = _sym("method", "Detail.load", "app/Detail.kt", (10, 20), "app.Detail.load")


def _stub(origin: Any = None, *, raw: Any = None) -> Edge:
    stub = make_unresolved_edge(
        "kotlin", CALLER.id, "load", 6, "test-pass", "test-run",
        call_construct="method", receiver_origin=origin,
    )
    if raw is not None:
        stub.meta = {**(stub.meta or {}), RECEIVER_ORIGIN_KEY: raw}
    return stub


class TestTheRecoveryLinker:
    """``show`` constructs a ``Detail`` and calls ``load`` on a receiver
    nothing typed."""

    @staticmethod
    def _recovered(stub: Edge) -> list[str]:
        edges = [
            Edge.create(src=CALLER.id, dst=DETAIL.id, edge_type="calls", line=3,
                        origin="test", evidence_type="ast_call_direct",
                        origin_run_id="test"),
            Edge.create(src=DETAIL.id, dst=LOAD.id, edge_type="contains", line=10,
                        origin="test", evidence_type="ast_call_direct",
                        origin_run_id="test"),
            stub,
        ]
        result = link_method_call_recovery(LinkerContext(
            repo_root=Path("/"), symbols=[CALLER, DETAIL, LOAD], edges=edges,
        ))
        return [edge.dst for edge in result.edges]

    def test_control_a_stub_that_says_nothing_is_guessed_at(self) -> None:
        assert self._recovered(_stub()) == [LOAD.id]

    def test_a_value_of_the_language_is_not_guessed_at(self) -> None:
        """``"x".load()``: no instance of the ``Detail`` the caller constructs."""
        assert self._recovered(_stub(builtin_value_origin())) == []

    def test_a_call_result_the_pass_left_untyped_is_still_guessed_at(self) -> None:
        """``open().load()`` with ``open`` a library's: the stub is no better
        informed than one that says nothing."""
        assert self._recovered(_stub(call_origin("open", argument_count=0))) == [LOAD.id]

    def test_a_malformed_value_is_no_origin(self) -> None:
        """A value the reader does not read states nothing: the stub is
        what it was without it."""
        assert self._recovered(_stub(raw={"kind": "call"})) == [LOAD.id]


class TestTheNameLinker:
    """``x.load()`` on an untyped ``x``, in a file whose analyzer screens
    library names: the repository's one ``load`` is bound by name."""

    @staticmethod
    def _bound(stub: Edge) -> list[str]:
        scope = ImportScope(own_namespace="app", library_names_screened=True)
        result = link_single_holder_name(LinkerContext(
            repo_root=Path("/"), symbols=[CALLER, DETAIL, LOAD], edges=[stub],
            import_scopes={CALLER.path: scope},
        ))
        return [edge.dst for edge in result.edges]

    def test_control_a_stub_that_says_nothing(self) -> None:
        assert self._bound(_stub()) == [LOAD.id]

    def test_a_types_method_is_not_called_on_a_value_of_the_language(self) -> None:
        """``"x".load()``: not the ``load`` of the repository's ``Detail``."""
        assert self._bound(_stub(builtin_value_origin())) == []

    def test_an_extension_is_called_on_a_value_of_the_language(self) -> None:
        """``fun String.load()`` beside ``Detail.load``: for a literal
        receiver the extension is the one holder; for a receiver nothing
        is said of, the two are a tie."""
        extension = Symbol(
            id="kotlin:app/Ext.kt:1-1:load:function", name="load", kind="function",
            language="kotlin", path="app/Ext.kt", qualified_name="app.load",
            span=Span(start_line=1, end_line=1, start_col=0, end_col=0),
            origin="test", origin_run_id="test-run", meta={"extension_receiver": "String"},
        )
        scope = ImportScope(own_namespace="app", library_names_screened=True)

        def bound(stub: Edge) -> list[str]:
            result = link_single_holder_name(LinkerContext(
                repo_root=Path("/"), symbols=[CALLER, DETAIL, LOAD, extension], edges=[stub],
                import_scopes={CALLER.path: scope},
            ))
            return [edge.dst for edge in result.edges]

        assert bound(_stub(builtin_value_origin())) == [extension.id]
        assert bound(_stub()) == []

    def test_a_call_origin_is_left_as_it_was(self) -> None:
        assert self._bound(_stub(call_origin("open", argument_count=0))) == [LOAD.id]

    def test_a_malformed_value_is_no_origin(self) -> None:
        assert self._bound(_stub(raw={"kind": "builtin_value", "x": 1})) == [LOAD.id]

    def test_sites_that_differ_are_not_a_bare_receiver(self) -> None:
        """``"x".load()`` beside ``y.load()`` in one caller fold into one stub
        that states neither: it is left unbound, not read as the second."""
        sites = [
            make_unresolved_edge("kotlin", CALLER.id, "load", line, "test-pass", "test-run",
                                 call_construct="method", receiver_origin=origin)
            for line, origin in ((6, builtin_value_origin()), (8, None))
        ]
        (folded,) = deduplicate_edges(sites)
        assert RECEIVER_ORIGIN_KEY not in (folded.meta or {})
        assert self._bound(folded) == []
