# SPDX-License-Identifier: AGPL-3.0-or-later
"""The shared pass types a receiver from where it came from (ADR-0064, "Step
1 after the rollout").

``val call = client.newCall(r); call.execute()``: the analyzer could not type
``call``, and says it is the result of ``newCall`` on a ``Client``
(``meta["receiver_origin"]``). The inherited-calls linker resolves that call
with the machinery a stub of it would get, from the same caller, reads the
type its callee declares it returns, from the CALLEE's place, and answers
``execute`` as Site 2 answers a typed receiver.

Every test drives ``link_inherited_calls`` with hand-built Kotlin- or
Java-shaped symbols and stubs; no analyzer is involved. Each asserts the
bind first and has a control that differs by the one thing under test.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from hypergumbo_core.analyze.base import make_unresolved_edge
from hypergumbo_core.import_scope import ImportScope
from hypergumbo_core.ir import Edge, Span, Symbol, deduplicate_edges
from hypergumbo_core.linkers.inherited_calls import link_inherited_calls
from hypergumbo_core.linkers.registry import LinkerContext, LinkerResult
from hypergumbo_core.receiver_origin import (
    DEPTH_CAP,
    RECEIVER_ORIGIN_KEY,
    builtin_value_origin,
    call_origin,
)


def _sym(
    kind: str, name: str, path: str, lines: tuple[int, int], qualified: str,
    *, language: str = "kotlin", **meta: Any,
) -> Symbol:
    return Symbol(
        id=f"{language}:{path}:{lines[0]}-{lines[1]}:{name}:{kind}", name=name, kind=kind,
        language=language, path=path, qualified_name=qualified,
        span=Span(start_line=lines[0], end_line=lines[1], start_col=0, end_col=0),
        origin="test", origin_run_id="test-run", meta=meta or None,
    )


def _one_param() -> list[dict[str, Any]]:
    return [{"name": "request", "type": "Request"}]


# The world: ``lib`` declares a ``Client`` whose ``newCall`` returns a ``Call``
# (written ``Call``, which ``lib`` declares), whose ``execute`` returns a
# ``Response``, whose ``body`` is the end of the chain. The caller, in ``app``,
# imports ``Client`` only.
CLIENT = _sym("class", "Client", "lib/Client.kt", (1, 30), "lib.Client")
NEW_CALL = _sym("method", "Client.newCall", "lib/Client.kt", (2, 5), "lib.Client.newCall",
                return_type="Call", parameters=_one_param())
CALL = _sym("class", "Call", "lib/Call.kt", (1, 30), "lib.Call")
EXECUTE = _sym("method", "Call.execute", "lib/Call.kt", (2, 5), "lib.Call.execute",
               return_type="Response?", parameters=[])
RESPONSE = _sym("class", "Response", "lib/Response.kt", (1, 30), "lib.Response")
BODY = _sym("method", "Response.body", "lib/Response.kt", (2, 5), "lib.Response.body",
            parameters=[])
RUN = _sym("function", "run", "app/Main.kt", (1, 20), "app.run")
WORLD = [CLIENT, NEW_CALL, CALL, EXECUTE, RESPONSE, BODY, RUN]


def _scopes(**extra: ImportScope) -> dict[str, ImportScope]:
    caller = ImportScope(own_namespace="app")
    caller.add_named("lib", "Client")
    scopes = {
        "app/Main.kt": caller,
        "lib/Client.kt": ImportScope(own_namespace="lib"),
        "lib/Call.kt": ImportScope(own_namespace="lib"),
        "lib/Response.kt": ImportScope(own_namespace="lib"),
    }
    scopes.update(extra)
    return scopes


def _stub(callee: str, *, raw_origin: Any = None, line: int = 9, **facts: Any) -> Edge:
    """``x.<callee>()`` in ``run``. ``receiver_origin=`` goes through the one
    writer; ``raw_origin`` is put in ``meta`` as a map read back may hold it."""
    stub = make_unresolved_edge(
        "kotlin", RUN.id, callee, line, "test-pass", "test-run",
        call_construct="method", argument_count=0, **facts,
    )
    if raw_origin is not None:
        stub.meta = {**(stub.meta or {}), RECEIVER_ORIGIN_KEY: raw_origin}
    return stub


def _link(stubs: list[Edge], symbols: list[Symbol] | None = None,
          scopes: dict[str, ImportScope] | None = None,
          edges: list[Edge] | None = None) -> LinkerResult:
    return link_inherited_calls(LinkerContext(
        repo_root=Path("/"), symbols=symbols if symbols is not None else WORLD,
        edges=[*(edges or []), *stubs],
        import_scopes=scopes if scopes is not None else _scopes(),
    ))


def _bound(result: LinkerResult) -> list[str]:
    return [e.dst for e in result.edges if e.edge_type == "calls"]


def _new_call() -> dict[str, Any] | None:
    """``client.newCall(r)`` with ``client: Client``."""
    return call_origin("newCall", argument_count=1, receiver_type_hint="Client",
                       call_construct="method")


class TestOneHop:
    """``val call = client.newCall(r); call.execute()``."""

    def test_the_receiver_is_typed_by_the_callees_return_type(self) -> None:
        stub = _stub("execute", receiver_origin=_new_call())
        result = _link([stub])
        (edge,) = result.edges
        assert edge.dst == EXECUTE.id
        assert edge.resolved_by == "receiver_type" and edge.confidence == 0.85
        assert edge.derived_from == [stub.id, CALL.id]
        assert edge.evidence_type == "ast_call" and edge.line == stub.line

    def test_control_without_the_origin_nothing_is_bound(self) -> None:
        assert _bound(_link([_stub("execute")])) == []

    def test_an_inline_receiver_is_the_same_fact(self) -> None:
        """``client.newCall(r).execute()``: the origin does not say whether
        the call was inline or bound to a local, and the answer is one."""
        inline = _stub("execute", receiver_origin=_new_call(), line=4)
        assert _bound(_link([inline])) == [EXECUTE.id]

    def test_a_method_the_typed_receiver_does_not_declare_stays_open(self) -> None:
        """``call.retry()``: the receiver is typed ``Call`` by its origin, and
        neither ``Call`` nor an ancestor declares ``retry``. No edge, and no
        refusal either: nothing was tied. Control: ``execute``, which ``Call``
        declares, binds (the first test of this class)."""
        result = _link([_stub("retry", receiver_origin=_new_call())])
        assert result.edges == []
        assert result.refused == []

    def test_a_method_the_type_inherits(self) -> None:
        """``Call`` extends ``Base``, which declares ``cancel``: Site 2's walk."""
        base = _sym("class", "Base", "lib/Base.kt", (1, 30), "lib.Base")
        cancel = _sym("method", "Base.cancel", "lib/Base.kt", (2, 5), "lib.Base.cancel",
                      parameters=[])
        extends = Edge.create(src=CALL.id, dst=base.id, edge_type="extends", line=1,
                              origin="test", origin_run_id="test-run")
        result = _link([_stub("cancel", receiver_origin=_new_call())],
                       symbols=[*WORLD, base, cancel], edges=[extends])
        (edge,) = result.edges
        assert edge.dst == cancel.id and edge.confidence == 0.70


class TestTwoHops:
    """``client.newCall(r).execute().body()``: the receiver of ``body`` is
    ``execute``'s result, whose receiver is ``newCall``'s."""

    @staticmethod
    def _origin() -> dict[str, Any] | None:
        return call_origin("execute", argument_count=0, call_construct="method",
                           receiver=_new_call())

    def test_each_link_is_typed_in_turn(self) -> None:
        result = _link([_stub("body", receiver_origin=self._origin())])
        assert _bound(result) == [BODY.id]

    def test_control_a_broken_inner_link_types_nothing(self) -> None:
        broken = call_origin("execute", argument_count=0, call_construct="method",
                             receiver=call_origin("nowhere", receiver_type_hint="Client"))
        assert _bound(_link([_stub("body", receiver_origin=broken)])) == []

    def test_a_builtin_value_under_the_chain_types_nothing(self) -> None:
        """``"x".execute().body()``: a call on a value of the language is not
        the repository's, whatever its name."""
        on_a_literal = call_origin("execute", argument_count=0, call_construct="method",
                                   receiver=builtin_value_origin())
        assert _bound(_link([_stub("body", receiver_origin=on_a_literal)])) == []


class TestTheProducingCallIsResolvedHere:
    def test_an_existing_edge_does_not_suppress_the_answer(self) -> None:
        """The caller already reaches ``newCall`` (an analyzer bound it): the
        pass draws no second edge for it, and still reads its result."""
        already = Edge.create(src=RUN.id, dst=NEW_CALL.id, edge_type="calls", line=3,
                              origin="test", origin_run_id="test-run",
                              evidence_type="ast_call")
        result = _link([_stub("execute", receiver_origin=_new_call())], edges=[already])
        assert _bound(result) == [EXECUTE.id]

    def test_the_producing_call_gets_no_edge_and_no_refusal(self) -> None:
        result = _link([_stub("execute", receiver_origin=_new_call())])
        assert NEW_CALL.id not in [e.dst for e in result.edges]
        assert result.refused == [] and result.consumed == []

    def test_a_construction(self) -> None:
        """Kotlin ``val r = Request(url); r.build()``: a bare call that names
        a type is a construction, and the receiver is of that type."""
        request = _sym("class", "Request", "lib/Request.kt", (1, 30), "lib.Request")
        build = _sym("method", "Request.build", "lib/Request.kt", (2, 5), "lib.Request.build",
                     parameters=[])
        scopes = _scopes()
        scopes["app/Main.kt"].add_open_wildcard("lib")
        construction = call_origin("Request", argument_count=1)
        result = _link([_stub("build", receiver_origin=construction)],
                       symbols=[*WORLD, request, build], scopes=scopes)
        (edge,) = result.edges
        assert edge.dst == build.id and (edge.derived_from or [])[1:] == [request.id]
        # Control: from a file that does not see ``Request``, nothing.
        assert _bound(_link([_stub("build", receiver_origin=construction)],
                            symbols=[*WORLD, request, build])) == []


class TestTheCalleesPlace:
    """okhttp: ``fun code(code: Int): Builder`` inside ``Response.Builder`` is
    ``Response.Builder``; a caller that imports ``Request.Builder`` would read
    ``Builder`` as that one."""

    RESPONSE_ = _sym("class", "Response", "okhttp3/Response.kt", (1, 90), "okhttp3.Response")
    R_BUILDER = _sym("class", "Response.Builder", "okhttp3/Response.kt", (10, 80),
                     "okhttp3.Response.Builder")
    CODE = _sym("method", "Response.Builder.code", "okhttp3/Response.kt", (12, 14),
                "okhttp3.Response.Builder.code", return_type="Builder",
                parameters=[{"name": "code", "type": "Int"}])
    R_BUILD = _sym("method", "Response.Builder.build", "okhttp3/Response.kt", (20, 22),
                   "okhttp3.Response.Builder.build", parameters=[])
    REQUEST_ = _sym("class", "Request", "okhttp3/Request.kt", (1, 90), "okhttp3.Request")
    Q_BUILDER = _sym("class", "Request.Builder", "okhttp3/Request.kt", (10, 80),
                     "okhttp3.Request.Builder")
    Q_BUILD = _sym("method", "Request.Builder.build", "okhttp3/Request.kt", (20, 22),
                   "okhttp3.Request.Builder.build", parameters=[])

    def _world(self) -> tuple[list[Symbol], dict[str, ImportScope]]:
        caller = ImportScope(own_namespace="app")
        caller.add_named("okhttp3", "Response")
        caller.add_named("okhttp3.Request", "Builder")
        return (
            [self.RESPONSE_, self.R_BUILDER, self.CODE, self.R_BUILD,
             self.REQUEST_, self.Q_BUILDER, self.Q_BUILD, RUN],
            {
                "app/Main.kt": caller,
                "okhttp3/Response.kt": ImportScope(own_namespace="okhttp3"),
                "okhttp3/Request.kt": ImportScope(own_namespace="okhttp3"),
            },
        )

    def test_the_callee_says_which_builder(self) -> None:
        """``val b = response.code(200); b.build()`` with ``response: Response.Builder``."""
        symbols, scopes = self._world()
        origin = call_origin("code", argument_count=1, receiver_type_hint="Response.Builder",
                             call_construct="method")
        result = _link([_stub("build", receiver_origin=origin)], symbols=symbols, scopes=scopes)
        assert _bound(result) == [self.R_BUILD.id]

    def test_control_the_callers_place_means_the_other_builder(self) -> None:
        symbols, scopes = self._world()
        result = _link([_stub("build", receiver_type_hint="Builder")],
                       symbols=symbols, scopes=scopes)
        assert _bound(result) == [self.Q_BUILD.id]


class TestTheRefusals:
    """Each origin types nothing, and the stub goes on as a stub without it
    (here: a call on an untyped receiver, which nothing binds). The control of
    each is ``TestOneHop``."""

    def test_the_link_does_not_resolve(self) -> None:
        origin = call_origin("nowhere", argument_count=1, receiver_type_hint="Client")
        assert _bound(_link([_stub("execute", receiver_origin=origin)])) == []

    def test_no_return_type(self) -> None:
        silent = _sym("method", "Client.newCall", "lib/Client.kt", (2, 5),
                      "lib.Client.newCall", parameters=_one_param())
        symbols = [silent if s is NEW_CALL else s for s in WORLD]
        assert _bound(_link([_stub("execute", receiver_origin=_new_call())],
                            symbols=symbols)) == []

    def test_a_return_type_that_is_not_a_type_name(self) -> None:
        # ``Call<Request>[]`` reduces to ``Call`` once its type arguments are
        # cut: an array of calls is not a call.
        for written in ("Call<Request>[]", "(Int) -> Call", "Call[]", "@Nullable Call", ""):
            odd = _sym("method", "Client.newCall", "lib/Client.kt", (2, 5),
                       "lib.Client.newCall", return_type=written, parameters=_one_param())
            symbols = [odd if s is NEW_CALL else s for s in WORLD]
            assert _bound(_link([_stub("execute", receiver_origin=_new_call())],
                                symbols=symbols)) == [], written

    def test_the_producing_call_is_a_tie(self) -> None:
        """``val c = make(); c.execute()`` where two packages the caller
        imports wholesale both declare ``make``."""
        one = _sym("function", "make", "p1/Make.kt", (1, 3), "p1.make", return_type="Call",
                   parameters=[])
        two = _sym("function", "make", "p2/Make.kt", (1, 3), "p2.make", return_type="Call",
                   parameters=[])
        scopes = _scopes()
        scopes["app/Main.kt"].add_open_wildcard("p1")
        scopes["app/Main.kt"].add_open_wildcard("p2")
        scopes["p1/Make.kt"] = ImportScope(own_namespace="p1")
        scopes["p2/Make.kt"] = ImportScope(own_namespace="p2")
        scopes["p1/Make.kt"].add_named("lib", "Call")
        scopes["p2/Make.kt"].add_named("lib", "Call")
        origin = call_origin("make", argument_count=0)
        result = _link([_stub("execute", receiver_origin=origin)],
                       symbols=[*WORLD, one, two], scopes=scopes)
        assert _bound(result) == []
        # The tie is the producing call's, not the stub's: nothing is stated
        # on the stub as refused.
        assert result.refused == []
        # Control: one package, one ``make``.
        result = _link([_stub("execute", receiver_origin=origin)],
                       symbols=[*WORLD, one], scopes=scopes)
        assert _bound(result) == [EXECUTE.id]

    def test_the_return_type_is_two_types_from_the_callee(self) -> None:
        """``newCall`` is declared in a file that imports two packages wholesale,
        each declaring a ``Call``."""
        other = _sym("class", "Call", "other/Call.kt", (1, 30), "other.Call")
        other_execute = _sym("method", "Call.execute", "other/Call.kt", (2, 5),
                             "other.Call.execute", parameters=[])
        moved = _sym("method", "Client.newCall", "net/Client.kt", (2, 5),
                     "net.Client.newCall", return_type="Call", parameters=_one_param())
        client = _sym("class", "Client", "net/Client.kt", (1, 30), "net.Client")
        callee_file = ImportScope(own_namespace="net")
        callee_file.add_open_wildcard("lib")
        callee_file.add_open_wildcard("other")
        caller = ImportScope(own_namespace="app")
        caller.add_named("net", "Client")
        scopes = {"app/Main.kt": caller, "net/Client.kt": callee_file}
        symbols = [client, moved, CALL, EXECUTE, other, other_execute, RUN]
        result = _link([_stub("execute", receiver_origin=_new_call())],
                       symbols=symbols, scopes=scopes)
        assert _bound(result) == []
        # Control: the callee's file imports one of them.
        callee_file = ImportScope(own_namespace="net")
        callee_file.add_open_wildcard("other")
        scopes["net/Client.kt"] = callee_file
        result = _link([_stub("execute", receiver_origin=_new_call())],
                       symbols=symbols, scopes=scopes)
        assert _bound(result) == [other_execute.id]

    def test_a_type_not_visible_from_the_callee(self) -> None:
        """``Call`` is declared in ``other``, which the callee's package does
        not import; the caller's does, and is not asked."""
        moved_call = _sym("class", "Call", "other/Call.kt", (1, 30), "other.Call")
        moved_execute = _sym("method", "Call.execute", "other/Call.kt", (2, 5),
                             "other.Call.execute", parameters=[])
        symbols = [CLIENT, NEW_CALL, moved_call, moved_execute, RUN]
        scopes = _scopes()
        scopes["app/Main.kt"].add_open_wildcard("other")
        scopes["other/Call.kt"] = ImportScope(own_namespace="other")
        result = _link([_stub("execute", receiver_origin=_new_call())],
                       symbols=symbols, scopes=scopes)
        assert _bound(result) == []
        # Control: the callee's file imports it.
        scopes["lib/Client.kt"].add_named("other", "Call")
        result = _link([_stub("execute", receiver_origin=_new_call())],
                       symbols=symbols, scopes=scopes)
        assert _bound(result) == [moved_execute.id]

    def test_a_malformed_value(self) -> None:
        malformed = {**(_new_call() or {}), "unknown": 1}
        assert _bound(_link([_stub("execute", raw_origin=malformed)])) == []
        # Control: the same value without the unknown key, put in the same way.
        assert _bound(_link([_stub("execute", raw_origin=_new_call())])) == [EXECUTE.id]


class TestTheDepthCap:
    """``start().next().next()...end()``: ``start(): Chain``, ``next(): Chain``."""

    CHAIN = _sym("class", "Chain", "lib/Chain.kt", (1, 30), "lib.Chain")
    NEXT = _sym("method", "Chain.next", "lib/Chain.kt", (2, 4), "lib.Chain.next",
                return_type="Chain", parameters=[])
    END = _sym("method", "Chain.end", "lib/Chain.kt", (5, 7), "lib.Chain.end", parameters=[])
    START = _sym("function", "start", "lib/Start.kt", (1, 3), "lib.start",
                 return_type="Chain", parameters=[])

    def _link_chain(self, links: int) -> list[str]:
        origin: dict[str, Any] = {"kind": "call", "callee": "start", "argument_count": 0}
        for _ in range(links - 1):
            origin = {"kind": "call", "callee": "next", "argument_count": 0,
                      "call_construct": "method", "receiver": origin}
        scopes = _scopes(**{"lib/Chain.kt": ImportScope(own_namespace="lib"),
                            "lib/Start.kt": ImportScope(own_namespace="lib")})
        scopes["app/Main.kt"].add_named("lib", "start")
        result = _link([_stub("end", raw_origin=origin)],
                       symbols=[*WORLD, self.CHAIN, self.NEXT, self.END, self.START],
                       scopes=scopes)
        return _bound(result)

    def test_at_the_cap_the_chain_is_typed(self) -> None:
        assert self._link_chain(DEPTH_CAP) == [self.END.id]

    def test_over_the_cap_nothing(self) -> None:
        assert self._link_chain(DEPTH_CAP + 1) == []


class TestOnlyWhereNothingElseSaysWhatTheReceiverIs:
    """A stub whose meta states a receiver fact and an origin (a merged or
    hand-edited map: the writer never puts both) is read by the fact."""

    def test_a_receiver_type_hint_wins(self) -> None:
        other = _sym("class", "Other", "lib/Other.kt", (1, 30), "lib.Other")
        other_execute = _sym("method", "Other.execute", "lib/Other.kt", (2, 5),
                             "lib.Other.execute", parameters=[])
        scopes = _scopes()
        scopes["app/Main.kt"].add_named("lib", "Other")
        stub = _stub("execute", receiver_type_hint="Other", raw_origin=_new_call())
        result = _link([stub], symbols=[*WORLD, other, other_execute], scopes=scopes)
        assert _bound(result) == [other_execute.id]

    def test_a_qualifier_inherited_field_or_parent_call_is_not_typed_by_it(self) -> None:
        for facts in ({"qualifier": "Nowhere"}, {"super_receiver": True, "enclosing_class": "X"},
                      {"inherited_field_receiver": "f", "enclosing_class": "X"}):
            stub = _stub("execute", raw_origin=_new_call(), **facts)
            assert _bound(_link([stub])) == [], facts


class TestPerCallSite:
    """Two calls of ``execute`` in one caller on receivers of different
    origins fold into one stub that states no one origin."""

    def test_sites_that_differ_are_left_unbound(self) -> None:
        other = call_origin("make", argument_count=0)
        stubs = [_stub("execute", receiver_origin=_new_call(), line=4),
                 _stub("execute", receiver_origin=other, line=6)]
        (folded,) = deduplicate_edges(stubs)
        assert RECEIVER_ORIGIN_KEY not in (folded.meta or {})
        assert _bound(_link([folded])) == []

    def test_control_sites_that_agree_are_bound(self) -> None:
        stubs = [_stub("execute", receiver_origin=_new_call(), line=4),
                 _stub("execute", receiver_origin=_new_call(), line=6)]
        (folded,) = deduplicate_edges(stubs)
        assert _bound(_link([folded])) == [EXECUTE.id]


class TestTheCalleesFileHasNoTable:
    """The callee's file handed over no import table: the written type is
    looked up by name, as a receiver_type_hint is from a file with none."""

    def test_one_type_of_the_name(self) -> None:
        scopes = _scopes()
        del scopes["lib/Client.kt"]
        assert _bound(_link([_stub("execute", receiver_origin=_new_call())],
                            scopes=scopes)) == [EXECUTE.id]

    def test_two_types_of_the_name_refuse(self) -> None:
        other = _sym("class", "Call", "other/Call.kt", (1, 30), "other.Call")
        other_execute = _sym("method", "Call.execute", "other/Call.kt", (2, 5),
                             "other.Call.execute", parameters=[])
        scopes = _scopes()
        del scopes["lib/Client.kt"]
        result = _link([_stub("execute", receiver_origin=_new_call())],
                       symbols=[*WORLD, other, other_execute], scopes=scopes)
        assert _bound(result) == []


class TestJavaShaped:
    """``pool.getResource().get(key)`` with ``pool: JedisPool``."""

    POOL = _sym("class", "JedisPool", "src/JedisPool.java", (1, 40), "redis.JedisPool",
                language="java")
    GET_RESOURCE = _sym("method", "JedisPool.getResource", "src/JedisPool.java", (2, 5),
                        "redis.JedisPool.getResource", language="java",
                        return_type="Jedis", parameters=[])
    POOL_GET = _sym("method", "JedisPool.get", "src/JedisPool.java", (6, 8),
                    "redis.JedisPool.get", language="java",
                    parameters=[{"name": "key", "type": "String"}])
    JEDIS = _sym("class", "Jedis", "src/Jedis.java", (1, 40), "redis.Jedis", language="java")
    GET = _sym("method", "Jedis.get", "src/Jedis.java", (2, 5), "redis.Jedis.get",
               language="java", parameters=[{"name": "key", "type": "String"}])
    MAIN = _sym("method", "App.main", "app/App.java", (2, 20), "app.App.main",
                language="java")

    def _link_java(self, origin: Any) -> list[str]:
        caller = ImportScope(own_namespace="app")
        caller.add_named("redis", "JedisPool")
        stub = make_unresolved_edge(
            "java", self.MAIN.id, "get", 5, "test-pass", "test-run",
            call_construct="method", argument_count=1, receiver_origin=origin,
        )
        return _bound(link_inherited_calls(LinkerContext(
            repo_root=Path("/"),
            symbols=[self.POOL, self.GET_RESOURCE, self.POOL_GET, self.JEDIS, self.GET,
                     self.MAIN],
            edges=[stub],
            import_scopes={"app/App.java": caller,
                           "src/JedisPool.java": ImportScope(own_namespace="redis"),
                           "src/Jedis.java": ImportScope(own_namespace="redis")},
        )))

    def test_the_resource_is_a_jedis(self) -> None:
        origin = call_origin("getResource", argument_count=0, receiver_type_hint="JedisPool",
                             call_construct="method")
        assert self._link_java(origin) == [self.GET.id]

    def test_a_type_use_is_not_an_answer(self) -> None:
        """``pool.missing().get(k)``: ``missing`` is not on ``JedisPool``,
        and Java's Site 2 records only that the caller USES the type. That is
        no callee, so ``get`` is not looked up on ``JedisPool``."""
        origin = call_origin("missing", argument_count=0, receiver_type_hint="JedisPool",
                             call_construct="method")
        assert self._link_java(origin) == []
