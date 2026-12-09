# SPDX-License-Identifier: AGPL-3.0-or-later
"""A tie among overloads is left unresolved, its candidates kept (ADR-0064
ruling 4; INV-jutog).

Where the argument count and the stated argument types leave several
overloads of one name on one type, in a language whose overloads are chosen
by their parameters' types (``argument_fit.judges``: Java, Kotlin, C#,
Swift, Scala), no
shared site picks one by declaration order any more: the stub stays
unresolved and the linker reports the tied declarations
(``LinkerResult.refused``), which the registry states on the stub as
``meta["candidates"]``. A language with no table keeps the pick it made
before. Every test has a control: the same call decided by its arguments,
or the same tie in a language that does not judge.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from hypergumbo_core.analyze.base import make_unresolved_edge
from hypergumbo_core.import_scope import ImportScope
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers.inherited_calls import link_inherited_calls
from hypergumbo_core.linkers.method_call_recovery import link_method_call_recovery
from hypergumbo_core.linkers.receiver_type_dispatch import link_receiver_type_dispatch
from hypergumbo_core.linkers.registry import LinkerContext, LinkerResult, stamp_refused
from hypergumbo_core.overload_arity import parameter_entry
from hypergumbo_core.receiver_origin import call_origin


def _sym(
    kind: str, name: str, path: str, lines: tuple[int, int], qualified: str,
    *, language: str = "java", params: list[tuple[str, str]] | None = None, **meta: Any,
) -> Symbol:
    if params is not None:
        meta["parameters"] = [parameter_entry(n, t) for n, t in params]
    return Symbol(
        id=f"{language}:{path}:{lines[0]}-{lines[1]}:{name}:{kind}", name=name, kind=kind,
        language=language, path=path, qualified_name=qualified,
        span=Span(start_line=lines[0], end_line=lines[1], start_col=0, end_col=0),
        origin="test", origin_run_id="test-run", meta=meta or None,
    )


def _world(language: str = "java", ext: str = "java") -> dict[str, Symbol]:
    """``lib.Jedis`` with ``set(String, String)`` then ``set(byte[], byte[])``,
    ``echo(String)`` beside ``setGetLater()``; the caller ``app.App.run``."""
    path = f"lib/Jedis.{ext}"
    bytes_ = "ByteArray" if language == "kotlin" else "byte[]"
    return {
        "jedis": _sym("class", "Jedis", path, (1, 40), "lib.Jedis", language=language),
        "strings": _sym("method", "Jedis.set", path, (3, 4), "lib.Jedis.set", language=language,
                        params=[("k", "String"), ("v", "String")]),
        "bytes": _sym("method", "Jedis.set", path, (5, 6), "lib.Jedis.set", language=language,
                      params=[("k", bytes_), ("v", bytes_)]),
        "inside": _sym("method", "Jedis.setLater", path, (20, 24), "lib.Jedis.setLater",
                       language=language, params=[]),
        "app": _sym("class", "App", f"app/App.{ext}", (1, 30), "app.App", language=language),
        "run": _sym("method", "App.run", f"app/App.{ext}", (2, 20), "app.App.run",
                    language=language, params=[]),
    }


def _scopes(ext: str = "java") -> dict[str, ImportScope]:
    caller = ImportScope(own_namespace="app")
    caller.add_named("lib", "Jedis")
    return {f"app/App.{ext}": caller, f"lib/Jedis.{ext}": ImportScope(own_namespace="lib")}


def _link(world: dict[str, Symbol], stubs: list[Edge], *, edges: list[Edge] | None = None,
          scopes: dict[str, ImportScope] | None = None, ext: str = "java") -> LinkerResult:
    return link_inherited_calls(LinkerContext(
        repo_root=Path("/"), symbols=list(world.values()), edges=[*(edges or []), *stubs],
        import_scopes=scopes if scopes is not None else _scopes(ext),
    ))


def _calls(result: LinkerResult) -> list[str]:
    return [e.dst for e in result.edges if e.edge_type == "calls"]


def _set(world: dict[str, Symbol], arguments: list[dict[str, Any]] | None,
         language: str = "java") -> Edge:
    return make_unresolved_edge(
        language, world["run"].id, "jedis.set", 5, "test-pass", "test-run",
        call_construct="method", receiver_type_hint="Jedis", argument_count=2,
        arguments=arguments,
    )


class TestSiteTwo:
    def test_a_tie_on_the_count_draws_nothing_and_keeps_both(self) -> None:
        world = _world()
        stub = _set(world, None)
        result = _link(world, [stub])
        assert _calls(result) == []
        assert result.refused == [(stub.id, [world["strings"].id, world["bytes"].id])]

    def test_control_the_stated_types_decide(self) -> None:
        world = _world()
        result = _link(world, [_set(world, [{"type": "String"}, {"type": "String"}])])
        assert _calls(result) == [world["strings"].id]
        assert result.refused == []

    def test_a_tie_the_types_leave_keeps_what_they_left(self) -> None:
        """``set(k, null)``: null is no definite mismatch for either."""
        world = _world()
        stub = _set(world, [{}, {"shape": "null"}])
        result = _link(world, [stub])
        assert _calls(result) == [] and len(result.refused) == 1

    def test_control_a_language_that_does_not_judge_keeps_the_last_listed(self) -> None:
        world = _world(language="groovy", ext="groovy")
        result = _link(world, [_set(world, None, language="groovy")], ext="groovy")
        assert _calls(result) == [world["bytes"].id]
        assert result.refused == []

    def test_a_scala_tie_on_the_count_is_unresolved_too(self) -> None:
        """Scala chooses among overloads by their first clause's parameter
        types and states no arguments: a tie on the count is a tie."""
        world = _world(language="scala", ext="scala")
        stub = _set(world, None, language="scala")
        result = _link(world, [stub], ext="scala")
        assert _calls(result) == []
        assert result.refused == [(stub.id, [world["strings"].id, world["bytes"].id])]

    def test_a_pick_the_caller_already_reaches_is_still_a_tie(self) -> None:
        """The caller has a resolved edge to the last-listed overload: before,
        the stub was stated consumed by it; a tie answers nothing."""
        world = _world()
        held = Edge.create(src=world["run"].id, dst=world["bytes"].id, edge_type="calls",
                           line=9, origin="java-pass", origin_run_id="r", is_resolved=True)
        stub = _set(world, None)
        result = _link(world, [stub], edges=[held])
        assert result.consumed == [] and len(result.refused) == 1

    def test_a_receiver_typed_by_its_origin_ties_too(self) -> None:
        """``connect().set(k, v)``: ``connect`` returns a ``Jedis``."""
        world = _world()
        world["connect"] = _sym("method", "App.connect", "app/App.java", (22, 24),
                                "app.App.connect", params=[], return_type="Jedis")
        origin = call_origin("connect", argument_count=0, enclosing_class="App")
        stub = make_unresolved_edge(
            "java", world["run"].id, "set", 6, "test-pass", "test-run",
            call_construct="method", argument_count=2, receiver_origin=origin,
        )
        result = _link(world, [stub])
        assert _calls(result) == []
        assert result.refused == [(stub.id, [world["strings"].id, world["bytes"].id])]

    def test_the_registry_states_the_candidates_on_the_stub(self) -> None:
        world = _world()
        stub = _set(world, None)
        stamp_refused(_link(world, [stub]), [stub], set())
        assert (stub.meta or {})["candidates"] == sorted(
            [world["strings"].id, world["bytes"].id])


class TestSiteOne:
    def _stub(self, world: dict[str, Symbol], language: str = "java") -> Edge:
        return make_unresolved_edge(
            language, world["inside"].id, "set", 21, "test-pass", "test-run",
            enclosing_class="Jedis", argument_count=2,
        )

    def test_a_tie_in_the_enclosing_type(self) -> None:
        world = _world()
        stub = self._stub(world)
        result = _link(world, [stub])
        assert _calls(result) == []
        assert result.refused == [(stub.id, [world["strings"].id, world["bytes"].id])]

    def test_a_tie_does_not_fall_through_to_a_function_of_the_name(self) -> None:
        """Kotlin: a top-level ``set`` of the package is no answer for a call
        the enclosing type's own overloads tie on."""
        world = _world(language="kotlin", ext="kt")
        world["top"] = _sym("function", "set", "lib/Top.kt", (1, 2), "lib.set",
                            language="kotlin", params=[("a", "Int"), ("b", "Int")])
        scopes = _scopes("kt")
        scopes["lib/Top.kt"] = ImportScope(own_namespace="lib")
        result = _link(world, [self._stub(world, "kotlin")], scopes=scopes, ext="kt")
        assert _calls(result) == [] and len(result.refused) == 1


KT_HANDLER = _sym("interface", "Handler", "app/Handler.kt", (1, 3), "app.Handler",
                  language="kotlin")
CHECK_A = _sym("function", "check", "app/Checks.kt", (1, 2), "app.check", language="kotlin",
               params=[("name", "String"), ("value", "Int")])
CHECK_B = _sym("function", "check", "app/Checks.kt", (4, 5), "app.check", language="kotlin",
               params=[("name", "String"), ("value", "Handler")])
KT_RUN = _sym("function", "run", "app/Main.kt", (1, 20), "app.run", language="kotlin")


class TestDeclaredName:
    def _result(self, arguments: list[dict[str, Any]] | None) -> tuple[Edge, LinkerResult]:
        stub = make_unresolved_edge(
            "kotlin", KT_RUN.id, "check", 3, "test-pass", "test-run",
            argument_count=2, arguments=arguments,
        )
        scopes = {path: ImportScope(own_namespace="app")
                  for path in ("app/Main.kt", "app/Checks.kt", "app/Handler.kt")}
        return stub, link_inherited_calls(LinkerContext(
            repo_root=Path("/"), symbols=[KT_HANDLER, CHECK_A, CHECK_B, KT_RUN],
            edges=[stub], import_scopes=scopes,
        ))

    def test_overloads_of_a_function_tie(self) -> None:
        stub, result = self._result(None)
        assert _calls(result) == []
        assert result.refused == [(stub.id, [CHECK_A.id, CHECK_B.id])]

    def test_control_a_lambda_decides(self) -> None:
        _stub, result = self._result([{"type": "String"}, {"shape": "lambda"}])
        assert _calls(result) == [CHECK_B.id] and result.refused == []


# A tie on a PRODUCING call: ``Request.Builder().url(x).build()``, three
# ``url`` overloads all returning ``Builder``.
BUILDER = _sym("class", "Builder", "lib/Builder.java", (1, 40), "lib.Builder")
URL_A = _sym("method", "Builder.url", "lib/Builder.java", (2, 3), "lib.Builder.url",
             params=[("u", "String")], return_type="Builder")
URL_B = _sym("method", "Builder.url", "lib/Builder.java", (4, 5), "lib.Builder.url",
             params=[("u", "URL")], return_type="Builder")
BUILD = _sym("method", "Builder.build", "lib/Builder.java", (6, 7), "lib.Builder.build",
             params=[])
OTHER = _sym("class", "Other", "lib/Other.java", (1, 9), "lib.Other")
ODD = _sym("method", "Other.build", "lib/Other.java", (2, 3), "lib.Other.build", params=[])
RUN = _sym("method", "App.run", "app/App.java", (2, 20), "app.App.run", params=[])


SINK_BUILDER = _sym("method", "App.sink", "app/App.java", (22, 23), "app.App.sink",
                   params=[("b", "Builder")])
SINK_STRING = _sym("method", "App.sink", "app/App.java", (24, 25), "app.App.sink",
                   params=[("s", "String")])


class TestAProducingCallThatTies:
    def _scopes(self, *, callee_table: bool = True) -> dict[str, ImportScope]:
        scopes = {"app/App.java": ImportScope(own_namespace="app"),
                  "lib/Other.java": ImportScope(own_namespace="lib")}
        if callee_table:
            scopes["lib/Builder.java"] = ImportScope(own_namespace="lib")
        scopes["app/App.java"].add_named("lib", "Builder")
        return scopes

    def _result(self, url_b: Symbol, *, callee_table: bool = True) -> tuple[Edge, LinkerResult]:
        scopes = self._scopes(callee_table=callee_table)
        origin = call_origin("url", argument_count=1, receiver_type_hint="Builder",
                             call_construct="method")
        stub = make_unresolved_edge(
            "java", RUN.id, "build", 8, "test-pass", "test-run", call_construct="method",
            argument_count=0, receiver_origin=origin,
        )
        return stub, link_inherited_calls(LinkerContext(
            repo_root=Path("/"), symbols=[BUILDER, URL_A, url_b, BUILD, OTHER, ODD, RUN],
            edges=[stub], import_scopes=scopes,
        ))

    def test_one_return_type_still_types_the_receiver(self) -> None:
        stub, result = self._result(URL_B)
        assert _calls(result) == [BUILD.id]
        assert result.refused == []  # the producing call's tie is stated nowhere

    def test_control_a_type_not_read_from_the_callees_place_types_nothing(self) -> None:
        """The callee's file handed over no table: ``Builder`` is looked up by
        name, which does not say it means one declaration."""
        _stub, result = self._result(URL_B, callee_table=False)
        assert _calls(result) == []

    def _sink(self, *urls: Symbol) -> list[str]:
        origin = call_origin("url", argument_count=1, receiver_type_hint="Builder",
                             call_construct="method")
        stub = make_unresolved_edge(
            "java", RUN.id, "sink", 9, "test-pass", "test-run", argument_count=1,
            enclosing_class="App", arguments=[{"origin": origin}],
        )
        app = _sym("class", "App", "app/App.java", (1, 30), "app.App")
        return _calls(link_inherited_calls(LinkerContext(
            repo_root=Path("/"),
            symbols=[BUILDER, *urls, app, SINK_BUILDER, SINK_STRING, RUN],
            edges=[stub], import_scopes=self._scopes(),
        )))

    def test_an_argument_from_a_tied_producing_call(self) -> None:
        """``sink(builder.url(x))`` among ``sink(Builder)`` and
        ``sink(String)``: the tie on ``url`` still gives a ``Builder``."""
        assert self._sink(URL_A, URL_B) == [SINK_BUILDER.id]

    def test_control_builtins_written_apart_are_two_types(self) -> None:
        """Tied ``url`` returning ``String`` and ``long``: no type, a tie."""
        as_string = _sym("method", "Builder.url", "lib/Builder.java", (2, 3),
                         "lib.Builder.url", params=[("u", "String")], return_type="String")
        as_long = _sym("method", "Builder.url", "lib/Builder.java", (4, 5),
                       "lib.Builder.url", params=[("u", "URL")], return_type="long")
        assert self._sink(as_string, as_long) == []

    def test_type_arguments_written_apart_are_one_declaration(self) -> None:
        url_a = _sym("method", "Builder.url", "lib/Builder.java", (2, 3), "lib.Builder.url",
                     params=[("u", "String")], return_type="Builder<String>")
        url_b = _sym("method", "Builder.url", "lib/Builder.java", (4, 5), "lib.Builder.url",
                     params=[("u", "URL")], return_type="Builder<byte[]>")
        scopes = self._scopes()
        origin = call_origin("url", argument_count=1, receiver_type_hint="Builder",
                             call_construct="method")
        stub = make_unresolved_edge(
            "java", RUN.id, "build", 8, "test-pass", "test-run", call_construct="method",
            argument_count=0, receiver_origin=origin,
        )
        result = link_inherited_calls(LinkerContext(
            repo_root=Path("/"), symbols=[BUILDER, url_a, url_b, BUILD, RUN],
            edges=[stub], import_scopes=scopes,
        ))
        assert _calls(result) == [BUILD.id]

    def test_control_two_return_types_type_nothing(self) -> None:
        url_b = _sym("method", "Builder.url", "lib/Builder.java", (4, 5), "lib.Builder.url",
                     params=[("u", "URL")], return_type="Other")
        _stub, result = self._result(url_b)
        assert _calls(result) == []


# The recovery linker: ``Pipeline().set(k, v)``.
PIPE = _sym("class", "Pipeline", "lib/Pipeline.kt", (1, 30), "lib.Pipeline", language="kotlin")
PIPE_A = _sym("method", "Pipeline.set", "lib/Pipeline.kt", (3, 4), "lib.Pipeline.set",
              language="kotlin", params=[("k", "String"), ("v", "String")])
PIPE_B = _sym("method", "Pipeline.set", "lib/Pipeline.kt", (5, 6), "lib.Pipeline.set",
              language="kotlin", params=[("k", "ByteArray"), ("v", "ByteArray")])
MAIN = _sym("function", "main", "app/Main.kt", (1, 20), "app.main", language="kotlin")


def _recovery(arguments: list[dict[str, Any]] | None, language: str = "kotlin",
              ) -> tuple[Edge, LinkerResult]:
    built = Edge.create(src=MAIN.id, dst=PIPE.id, edge_type="calls", line=4,
                        origin="test", origin_run_id="test-run")
    contains = [Edge.create(src=PIPE.id, dst=m.id, edge_type="contains", line=1,
                            origin="test", origin_run_id="test-run") for m in (PIPE_A, PIPE_B)]
    stub = make_unresolved_edge(
        language, MAIN.id, "set", 4, "test-pass", "test-run",
        call_construct="method", argument_count=2, arguments=arguments,
    )
    main = MAIN if language == "kotlin" else _sym(
        "function", "main", "app/Main.kt", (1, 20), "app.main", language=language)
    ctx = LinkerContext(repo_root=Path("/"), symbols=[PIPE, PIPE_A, PIPE_B, main],
                        edges=[built, *contains, stub])
    return stub, link_method_call_recovery(ctx)


class TestRecovery:
    def test_a_tie_draws_nothing_and_keeps_both(self) -> None:
        stub, result = _recovery(None)
        assert result.edges == []
        assert result.refused == [(stub.id, [PIPE_A.id, PIPE_B.id])]

    def test_control_the_stated_types_decide(self) -> None:
        _stub, result = _recovery([{"type": "String"}, {"type": "String"}])
        assert [e.dst for e in result.edges] == [PIPE_A.id] and result.refused == []


PUT_A = _sym("function", "put", "lib/Ext.kt", (1, 2), "lib.put", language="kotlin",
             params=[("x", "String")], extension_receiver="Foo")
PUT_B = _sym("function", "put", "lib/Ext.kt", (3, 4), "lib.put", language="kotlin",
             params=[("x", "Int")], extension_receiver="Foo")


class TestDispatch:
    def _result(self, arguments: list[dict[str, Any]] | None) -> tuple[Edge, LinkerResult]:
        stub = make_unresolved_edge(
            "kotlin", MAIN.id, "put", 5, "test-pass", "test-run",
            call_construct="method", receiver_type_hint="Foo", argument_count=1,
            arguments=arguments,
        )
        return stub, link_receiver_type_dispatch(LinkerContext(
            repo_root=Path("/"), symbols=[PUT_A, PUT_B, MAIN], edges=[stub],
        ))

    def test_withholding_keeps_the_candidates(self) -> None:
        stub, result = self._result(None)
        assert result.edges == []
        assert result.refused == [(stub.id, [PUT_A.id, PUT_B.id])]

    def test_control_the_stated_type_decides(self) -> None:
        _stub, result = self._result([{"type": "Int"}])
        assert [e.dst for e in result.edges] == [PUT_B.id] and result.refused == []
