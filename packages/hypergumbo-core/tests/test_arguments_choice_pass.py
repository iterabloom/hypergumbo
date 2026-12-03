# SPDX-License-Identifier: AGPL-3.0-or-later
"""The shared sites choose among overloads by the arguments a call states
(ADR-0064, "Step 1 after the rollout", ruling 2; ``argument_fit``,
``overload_arity.best_by_arguments``).

Sites: the inherited-calls linker's Sites 1 and 2 (the walkers' index, through
``_admitting``), its declared-name step, its construction's initializer, the
recovery linker's pick, and the receiver-type dispatch linker. Every test
drives a linker with hand-built symbols and stubs and has a control: the same
stub with no ``arguments``, which keeps the pick the site made before (the
last-listed overload, or the first by position in the declared-name step).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from hypergumbo_core.analyze.base import make_unresolved_edge
from hypergumbo_core.argument_fit import NOT_DECLARED, Meant
from hypergumbo_core.import_scope import ImportScope
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers.inherited_calls import ArgumentTypes, link_inherited_calls
from hypergumbo_core.linkers.method_call_recovery import link_method_call_recovery
from hypergumbo_core.linkers.receiver_type_dispatch import link_receiver_type_dispatch
from hypergumbo_core.linkers.registry import LinkerContext, LinkerResult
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


def _extends(child: Symbol, parent: Symbol) -> Edge:
    return Edge.create(src=child.id, dst=parent.id, edge_type="extends", line=1,
                       origin="test", origin_run_id="test-run")


# The Java world: ``lib`` declares ``Jedis`` with two ``set`` overloads, the
# one for strings listed first; the caller, in ``app``, imports ``Jedis``.
JEDIS = _sym("class", "Jedis", "lib/Jedis.java", (1, 40), "lib.Jedis")
SET_STRINGS = _sym("method", "Jedis.set", "lib/Jedis.java", (3, 4), "lib.Jedis.set",
                   params=[("key", "String"), ("value", "String")])
SET_BYTES = _sym("method", "Jedis.set", "lib/Jedis.java", (5, 6), "lib.Jedis.set",
                 params=[("key", "byte[]"), ("value", "byte[]")])
PARAMS = _sym("class", "SetParams", "lib/SetParams.java", (1, 9), "lib.SetParams")
SETGET_STRINGS = _sym("method", "Jedis.setGet", "lib/Jedis.java", (8, 9), "lib.Jedis.setGet",
                      params=[("k", "String"), ("v", "String"), ("p", "SetParams")])
SETGET_BYTES = _sym("method", "Jedis.setGet", "lib/Jedis.java", (10, 11), "lib.Jedis.setGet",
                    params=[("k", "byte[]"), ("v", "byte[]"), ("p", "SetParams")])
SETGET_CALLER = _sym("method", "Jedis.setGetLater", "lib/Jedis.java", (20, 24),
                     "lib.Jedis.setGetLater", params=[])
RUN = _sym("method", "App.run", "app/App.java", (2, 20), "app.App.run", params=[])
APP = _sym("class", "App", "app/App.java", (1, 30), "app.App")
WORLD = [JEDIS, SET_STRINGS, SET_BYTES, PARAMS, SETGET_STRINGS, SETGET_BYTES,
         SETGET_CALLER, APP, RUN]


def _scopes() -> dict[str, ImportScope]:
    caller = ImportScope(own_namespace="app")
    caller.add_named("lib", "Jedis")
    return {"app/App.java": caller, "lib/Jedis.java": ImportScope(own_namespace="lib"),
            "lib/SetParams.java": ImportScope(own_namespace="lib")}


def _link(stubs: list[Edge], symbols: list[Symbol] | None = None,
          edges: list[Edge] | None = None,
          scopes: dict[str, ImportScope] | None = None) -> LinkerResult:
    return link_inherited_calls(LinkerContext(
        repo_root=Path("/"), symbols=symbols if symbols is not None else WORLD,
        edges=[*(edges or []), *stubs],
        import_scopes=scopes if scopes is not None else _scopes(),
    ))


def _bound(result: LinkerResult) -> list[str]:
    return [e.dst for e in result.edges if e.edge_type == "calls"]


def _types(*written: str | None) -> list[dict[str, Any]]:
    return [{"type": w} if w else {} for w in written]


def _set_stub(arguments: list[dict[str, Any]] | None) -> Edge:
    return make_unresolved_edge(
        "java", RUN.id, "jedis.set", 5, "test-pass", "test-run",
        call_construct="method", receiver_type_hint="Jedis", argument_count=2,
        arguments=arguments,
    )


class TestSiteTwo:
    """``jedis.set("foo", "bar")`` on a typed receiver."""

    def test_the_stated_types_choose(self) -> None:
        assert _bound(_link([_set_stub(_types("String", "String"))])) == [SET_STRINGS.id]
        assert _bound(_link([_set_stub(_types("byte[]", "byte[]"))])) == [SET_BYTES.id]

    def test_control_without_arguments_the_last_listed_is_kept(self) -> None:
        assert _bound(_link([_set_stub(None)])) == [SET_BYTES.id]

    def test_control_arguments_that_decide_nothing_keep_the_last_listed(self) -> None:
        assert _bound(_link([_set_stub(_types(None, None))])) == [SET_BYTES.id]


class TestSiteOne:
    """``setGet(key, value, params)`` written inside ``Jedis``."""

    def _stub(self, arguments: list[dict[str, Any]] | None) -> Edge:
        return make_unresolved_edge(
            "java", SETGET_CALLER.id, "setGet", 21, "test-pass", "test-run",
            enclosing_class="Jedis", argument_count=3, arguments=arguments,
        )

    def test_the_stated_types_choose(self) -> None:
        stub = self._stub(_types("String", "String", "SetParams"))
        assert _bound(_link([stub])) == [SETGET_STRINGS.id]

    def test_control_without_arguments(self) -> None:
        assert _bound(_link([self._stub(None)])) == [SETGET_BYTES.id]


# Ancestors: ``Derived extends Base``; ``take(Base)`` is listed before
# ``take(Other)``.
BASE = _sym("class", "Base", "lib/Base.java", (1, 9), "lib.Base")
OTHER = _sym("class", "Other", "lib/Other.java", (1, 9), "lib.Other")
MID = _sym("class", "Mid", "lib/Mid.java", (1, 9), "lib.Mid")
TAKE_BASE = _sym("method", "Jedis.take", "lib/Jedis.java", (12, 13), "lib.Jedis.take",
                 params=[("x", "Base")])
TAKE_OTHER = _sym("method", "Jedis.take", "lib/Jedis.java", (14, 15), "lib.Jedis.take",
                  params=[("x", "Other")])


def _derived(*bases: str) -> Symbol:
    return _sym("class", "Derived", "lib/Derived.java", (1, 9), "lib.Derived",
                base_classes=list(bases))


def _take_stub() -> Edge:
    return make_unresolved_edge(
        "java", RUN.id, "jedis.take", 6, "test-pass", "test-run",
        call_construct="method", receiver_type_hint="Jedis", argument_count=1,
        arguments=[{"type": "Derived"}],
    )


class TestAncestors:
    def _scopes(self) -> dict[str, ImportScope]:
        scopes = _scopes()
        scopes["app/App.java"].add_named("lib", "Derived")
        for path in ("lib/Base.java", "lib/Other.java", "lib/Derived.java", "lib/Mid.java"):
            scopes[path] = ImportScope(own_namespace="lib")
        return scopes

    def test_a_subclass_fits_its_ancestor_and_not_another_type(self) -> None:
        derived = _derived("Base")
        derived.meta = {"base_classes": ["Base", 3]}  # a value no producer writes: skipped
        result = _link([_take_stub()], [*WORLD, BASE, OTHER, derived, TAKE_BASE, TAKE_OTHER],
                       edges=[_extends(derived, BASE)], scopes=self._scopes())
        assert _bound(result) == [TAKE_BASE.id]

    def test_control_a_base_no_edge_reached_decides_nothing(self) -> None:
        """``Derived`` also writes ``Mid``, which the repository declares and
        no edge reached: its ancestors are not known, so ``Other`` is no
        definite mismatch and the last-listed is kept."""
        derived = _derived("Base", "Mid")
        result = _link([_take_stub()],
                       [*WORLD, BASE, OTHER, MID, derived, TAKE_BASE, TAKE_OTHER],
                       edges=[_extends(derived, BASE)], scopes=self._scopes())
        assert _bound(result) == [TAKE_OTHER.id]


# Kotlin: two top-level ``check`` functions of one package, the one taking an
# ``Int`` declared first; the caller is in the same package.
HANDLER = _sym("interface", "Handler", "app/Handler.kt", (1, 3), "app.Handler",
               language="kotlin")
CHECK_INT = _sym("function", "check", "app/Checks.kt", (1, 2), "app.check", language="kotlin",
                 params=[("name", "String"), ("value", "Int")])
CHECK_HANDLER = _sym("function", "check", "app/Checks.kt", (4, 5), "app.check",
                     language="kotlin", params=[("name", "String"), ("value", "Handler")])
KT_RUN = _sym("function", "run", "app/Main.kt", (1, 20), "app.run", language="kotlin",
              params=[])


class TestDeclaredName:
    """``check("x") { .. }``: a bare call naming a function of the package."""

    def _link(self, arguments: list[dict[str, Any]] | None) -> list[str]:
        stub = make_unresolved_edge(
            "kotlin", KT_RUN.id, "check", 3, "test-pass", "test-run",
            argument_count=2, arguments=arguments,
        )
        scopes = {path: ImportScope(own_namespace="app")
                  for path in ("app/Main.kt", "app/Checks.kt", "app/Handler.kt")}
        return _bound(_link([stub], [HANDLER, CHECK_INT, CHECK_HANDLER, KT_RUN], scopes=scopes))

    def test_a_lambda_is_no_int(self) -> None:
        assert self._link([{"type": "String"}, {"shape": "lambda"}]) == [CHECK_HANDLER.id]

    def test_control_without_arguments_the_first_by_position(self) -> None:
        assert self._link(None) == [CHECK_INT.id]


# An argument that is a call's result: ``builder.url(server.url("/"))``. The
# three ``url`` overloads take an ``HttpUrl`` (a repository type), a
# ``String`` and a library ``URL``, the library one listed last.
SERVER = _sym("class", "MockWebServer", "lib/MockWebServer.java", (1, 20), "lib.MockWebServer")
SERVER_URL = _sym("method", "MockWebServer.url", "lib/MockWebServer.java", (2, 3),
                  "lib.MockWebServer.url", params=[("path", "String")], return_type="HttpUrl")
SERVER_START = _sym("method", "MockWebServer.start", "lib/MockWebServer.java", (4, 5),
                    "lib.MockWebServer.start", params=[])
HTTP_URL = _sym("class", "HttpUrl", "lib/HttpUrl.java", (1, 9), "lib.HttpUrl")
BUILDER = _sym("class", "Builder", "lib/Builder.java", (1, 30), "lib.Builder")
URL_HTTP = _sym("method", "Builder.url", "lib/Builder.java", (2, 3), "lib.Builder.url",
                params=[("url", "HttpUrl")])
URL_STRING = _sym("method", "Builder.url", "lib/Builder.java", (4, 5), "lib.Builder.url",
                  params=[("url", "String")])
URL_URL = _sym("method", "Builder.url", "lib/Builder.java", (6, 7), "lib.Builder.url",
               params=[("url", "URL")])


class TestAnArgumentStatedByItsOrigin:
    def _link(self, origin: dict[str, Any] | None) -> list[str]:
        scopes = _scopes()
        scopes["app/App.java"].add_named("lib", "Builder")
        scopes["app/App.java"].add_named("lib", "MockWebServer")
        for path in ("lib/MockWebServer.java", "lib/HttpUrl.java", "lib/Builder.java"):
            scopes[path] = ImportScope(own_namespace="lib")
        stub = make_unresolved_edge(
            "java", RUN.id, "builder.url", 7, "test-pass", "test-run",
            call_construct="method", receiver_type_hint="Builder", argument_count=1,
            arguments=[{"origin": origin}] if origin is not None else None,
        )
        symbols = [*WORLD, SERVER, SERVER_URL, SERVER_START, HTTP_URL, BUILDER, URL_HTTP,
                   URL_STRING, URL_URL]
        return _bound(_link([stub], symbols, scopes=scopes))

    def test_typed_from_the_producing_calls_return_type(self) -> None:
        origin = call_origin("url", argument_count=1, receiver_type_hint="MockWebServer",
                             call_construct="method")
        assert origin is not None
        assert self._link(origin) == [URL_HTTP.id]

    def test_control_without_arguments_the_last_listed(self) -> None:
        assert self._link(None) == [URL_URL.id]

    def test_control_a_producing_call_that_declares_no_return_type(self) -> None:
        origin = call_origin("start", argument_count=0, receiver_type_hint="MockWebServer",
                             call_construct="method")
        assert origin is not None
        assert self._link(origin) == [URL_URL.id]

    def test_control_a_producing_call_nothing_resolves(self) -> None:
        origin = call_origin("nowhere", argument_count=0, receiver_type_hint="MockWebServer",
                             call_construct="method")
        assert origin is not None
        assert self._link(origin) == [URL_URL.id]


# The types an origin gives, read from the producing call's own place:
# ``jedis.put(k, value.getBytes())`` among ``put(String, byte[])`` (first)
# and ``put(String, String)``; ``jedis.put(k, value.name())``; and a Kotlin
# construction ``send(HttpUrl())`` among ``send(String)`` (first) and
# ``send(HttpUrl)``.
VALUE = _sym("class", "Value", "lib/Value.java", (1, 9), "lib.Value")
GET_BYTES = _sym("method", "Value.getBytes", "lib/Value.java", (2, 3), "lib.Value.getBytes",
                 params=[], return_type="byte[]")
NAME = _sym("method", "Value.name", "lib/Value.java", (4, 5), "lib.Value.name",
            params=[], return_type="String")
PUT_BYTES = _sym("method", "Jedis.put", "lib/Jedis.java", (30, 31), "lib.Jedis.put",
                 params=[("k", "String"), ("v", "byte[]")])
PUT_STRINGS = _sym("method", "Jedis.put", "lib/Jedis.java", (32, 33), "lib.Jedis.put",
                   params=[("k", "String"), ("v", "String")])
KT_URL = _sym("class", "HttpUrl", "app/HttpUrl.kt", (1, 9), "app.HttpUrl", language="kotlin")
SEND_STRING = _sym("function", "send", "app/Send.kt", (1, 2), "app.send", language="kotlin",
                   params=[("s", "String")])
SEND_URL = _sym("function", "send", "app/Send.kt", (3, 4), "app.send", language="kotlin",
                params=[("u", "HttpUrl")])


class TestWhatAnOriginGives:
    def _put(self, producer: str | None) -> list[str]:
        scopes = _scopes()
        scopes["app/App.java"].add_named("lib", "Value")
        scopes["lib/Value.java"] = ImportScope(own_namespace="lib")
        origin = call_origin(producer, argument_count=0, receiver_type_hint="Value",
                             call_construct="method") if producer else None
        stub = make_unresolved_edge(
            "java", RUN.id, "jedis.put", 8, "test-pass", "test-run",
            call_construct="method", receiver_type_hint="Jedis", argument_count=2,
            arguments=[{"type": "String"}, {"origin": origin}] if origin else None,
        )
        return _bound(_link([stub], [*WORLD, VALUE, GET_BYTES, NAME, PUT_BYTES, PUT_STRINGS],
                            scopes=scopes))

    def test_an_array_as_written(self) -> None:
        assert self._put("getBytes") == [PUT_BYTES.id]

    def test_a_builtin_the_repository_does_not_declare(self) -> None:
        assert self._put("name") == [PUT_STRINGS.id]

    def test_control_without_arguments_the_last_listed(self) -> None:
        assert self._put(None) == [PUT_STRINGS.id]

    def _send(self, arguments: list[dict[str, Any]] | None) -> list[str]:
        stub = make_unresolved_edge(
            "kotlin", KT_RUN.id, "send", 4, "test-pass", "test-run",
            argument_count=1, arguments=arguments,
        )
        scopes = {path: ImportScope(own_namespace="app")
                  for path in ("app/Main.kt", "app/Send.kt", "app/HttpUrl.kt")}
        return _bound(_link([stub], [KT_URL, SEND_STRING, SEND_URL, KT_RUN], scopes=scopes))

    def test_a_construction_gives_its_type(self) -> None:
        origin = call_origin("HttpUrl", argument_count=0)
        assert self._send([{"origin": origin}]) == [SEND_URL.id]

    def test_control_without_arguments_the_first_by_position(self) -> None:
        assert self._send(None) == [SEND_STRING.id]


# The recovery linker: ``Pipeline().set(k, v)``.
PIPE = _sym("class", "Pipeline", "lib/Pipeline.kt", (1, 30), "lib.Pipeline", language="kotlin")
PIPE_STRINGS = _sym("method", "Pipeline.set", "lib/Pipeline.kt", (3, 4), "lib.Pipeline.set",
                    language="kotlin", params=[("k", "String"), ("v", "String")])
PIPE_BYTES = _sym("method", "Pipeline.set", "lib/Pipeline.kt", (5, 6), "lib.Pipeline.set",
                  language="kotlin", params=[("k", "ByteArray"), ("v", "ByteArray")])
PIPE_RUN = _sym("function", "main", "app/Main.kt", (1, 20), "app.main", language="kotlin")


def _contains(owner: Symbol, member: Symbol) -> Edge:
    return Edge.create(src=owner.id, dst=member.id, edge_type="contains", line=1,
                       origin="test", origin_run_id="test-run")


class TestRecovery:
    def _recovered(self, arguments: list[dict[str, Any]] | None) -> list[str]:
        built = Edge.create(src=PIPE_RUN.id, dst=PIPE.id, edge_type="calls", line=4,
                            origin="test", origin_run_id="test-run")
        stub = make_unresolved_edge(
            "kotlin", PIPE_RUN.id, "set", 4, "test-pass", "test-run",
            call_construct="method", argument_count=2, arguments=arguments,
        )
        ctx = LinkerContext(
            repo_root=Path("/"), symbols=[PIPE, PIPE_STRINGS, PIPE_BYTES, PIPE_RUN],
            edges=[built, _contains(PIPE, PIPE_STRINGS), _contains(PIPE, PIPE_BYTES), stub],
        )
        return [e.dst for e in link_method_call_recovery(ctx).edges]

    def test_the_stated_types_choose(self) -> None:
        assert self._recovered(_types("String", "String")) == [PIPE_STRINGS.id]

    def test_control_without_arguments_the_last(self) -> None:
        assert self._recovered(None) == [PIPE_BYTES.id]
        assert self._recovered(_types(None, None)) == [PIPE_BYTES.id]


# The receiver-type dispatch linker: two extensions ``Foo.put``.
PUT_STRING = _sym("function", "put", "lib/Ext.kt", (1, 2), "lib.put", language="kotlin",
                  params=[("x", "String")], extension_receiver="Foo")
PUT_INT = _sym("function", "put", "lib/Ext.kt", (3, 4), "lib.put", language="kotlin",
               params=[("x", "Int")], extension_receiver="Foo")


class TestDispatch:
    def _dispatched(self, arguments: list[dict[str, Any]] | None) -> list[str]:
        stub = make_unresolved_edge(
            "kotlin", PIPE_RUN.id, "put", 5, "test-pass", "test-run",
            call_construct="method", receiver_type_hint="Foo", argument_count=1,
            arguments=arguments,
        )
        ctx = LinkerContext(repo_root=Path("/"), symbols=[PUT_STRING, PUT_INT, PIPE_RUN],
                            edges=[stub])
        return [e.dst for e in link_receiver_type_dispatch(ctx).edges]

    def test_the_stated_type_chooses(self) -> None:
        assert self._dispatched(_types("Int")) == [PUT_INT.id]
        assert self._dispatched(_types("String")) == [PUT_STRING.id]

    def test_control_two_candidates_withhold(self) -> None:
        assert self._dispatched(None) == []
        assert self._dispatched(_types(None)) == []


# The construction's initializer (C++, the language whose walks read it):
# ``A a(c, d)`` among ``A(Cfg, Cfg)`` and ``A(Other, Other)`` (two arguments:
# one is what C++'s implicit copy constructor takes, which the count cannot
# choose against). C++ has no table, so only the same declaration is said,
# and it suffices.
CPP_PATH = "src/a.cpp"


def _cpp(kind: str, name: str, line: int, *params: tuple[str, str]) -> Symbol:
    return _sym(kind, name, CPP_PATH, (line, line), name, language="cpp",
                params=list(params) if kind == "method" else None)


class TestInitializer:
    def _drawn(self, arguments: list[dict[str, Any]] | None) -> list[str]:
        a, cfg, other = _cpp("struct", "A", 1), _cpp("struct", "Cfg", 20), _cpp("struct", "Other", 30)
        a.span = Span(start_line=1, end_line=9, start_col=0, end_col=0)
        by_cfg = _cpp("method", "A::A", 2, ("c", "Cfg"), ("d", "Cfg"))
        by_other = _cpp("method", "A::A", 3, ("o", "Other"), ("p", "Other"))
        caller = _cpp("function", "run", 40)
        stub = make_unresolved_edge(
            "cpp", caller.id, "A", 41, "test-pass", "test-run", instantiates=True,
            argument_count=2, arguments=arguments,
        )
        edges = link_inherited_calls(LinkerContext(
            repo_root=Path("/"), symbols=[a, cfg, other, by_cfg, by_other, caller], edges=[stub],
            import_scopes={CPP_PATH: ImportScope()},
        )).edges
        return [e.dst for e in edges]

    def test_the_one_exact_initializer_gets_the_second_edge(self) -> None:
        drawn = self._drawn(_types("Cfg", "Cfg"))
        assert len(drawn) == 2 and drawn[1].endswith(":2-2:A::A:method")

    def test_control_without_arguments_only_the_type(self) -> None:
        assert len(self._drawn(None)) == 1
        assert len(self._drawn(_types("Cfg", None))) == 1


class TestTheWorld:
    """``ArgumentTypes``: what the pass answers ``argument_fit``."""

    def _types(self, scopes: dict[str, ImportScope]) -> ArgumentTypes:
        return ArgumentTypes.of(LinkerContext(
            repo_root=Path("/"), symbols=[*WORLD, BASE, OTHER, HANDLER],
            edges=[], import_scopes=scopes,
        ))

    def test_a_file_with_no_table_says_only_what_no_type_has(self) -> None:
        world = self._types({})
        assert world.meant("String", RUN) == NOT_DECLARED
        assert world.meant("Jedis", RUN) is None
        assert world.meant("() -> Unit", RUN) is None

    def test_from_the_places_table(self) -> None:
        world = self._types(_scopes())
        assert world.meant("Jedis", RUN) == Meant(frozenset({JEDIS.id}))
        assert world.meant("Base", RUN) == NOT_DECLARED  # not imported
        assert world.meant("Jedis", RUN) == world.meant("Jedis<String>", RUN)

    def test_a_namesake_with_no_qualified_name_cannot_be_told(self) -> None:
        anon = _sym("class", "Anon", "lib/Anon.java", (1, 2), "lib.Anon")
        anon.qualified_name = None
        scopes = _scopes()
        scopes["app/App.java"].add_named("lib", "Anon")
        world = ArgumentTypes.of(LinkerContext(
            repo_root=Path("/"), symbols=[*WORLD, anon], edges=[], import_scopes=scopes,
        ))
        assert world.meant("Anon", RUN) is None

    def test_class_or_interface(self) -> None:
        world = self._types({})
        assert world.is_class(frozenset({BASE.id}))
        assert not world.is_class(frozenset({HANDLER.id}))
        assert not world.is_class(frozenset())
