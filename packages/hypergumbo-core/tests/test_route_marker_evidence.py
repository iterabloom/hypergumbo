# SPDX-License-Identifier: AGPL-3.0-or-later
"""An analyzer's route marker stays only with the evidence a framework label
needs (route_evidence).

The analyzers mint a route marker for a call shaped like a registration:
``get '/x' do`` in any Ruby file, ``Route::get(...)`` in any PHP file,
``app.get('/x', h)`` in any JavaScript file, ``r.GET("/x", h)`` in any Go
file. A repository with no web framework then has HTTP routes. The marker
names no framework, so the evidence asked for is one of a web framework of
the marker's language: the declared dependency in a language whose names
arrive by convention (Ruby, PHP, Elixir, a Play routes file), the import
reaching the file in one whose files import their names.
"""

from __future__ import annotations

from pathlib import Path

from hypergumbo_core.analyze.base import make_route_symbol
from hypergumbo_core.framework_patterns import clear_pattern_cache
from hypergumbo_core.ir import Edge, Span, Symbol, UsageContext
from hypergumbo_core.route_evidence import (
    drop_unevidenced_route_markers,
    server_frameworks,
)

import pytest


@pytest.fixture(autouse=True)
def _fresh_patterns() -> None:
    clear_pattern_cache()


def _marker(language: str, path: str, line: int = 3, **meta: object) -> Symbol:
    return make_route_symbol(
        language=language, path=path, span=Span(line, line, 0, 9), method="GET",
        route_path="/x", origin=f"{language}-v1", origin_run_id="run:t",
        extra_meta=dict(meta) or None,
    )


def _file(language: str, path: str) -> Symbol:
    return Symbol(
        id=f"{language}:{path}:1-1:file:file", name="file", kind="file",
        language=language, path=path, span=Span(1, 1, 0, 0), meta={},
    )


def _imports(src: Symbol, language: str, target: str, name: str = "x") -> Edge:
    return Edge.create(
        src=src.id, dst=f"{language}:{target}:0-0:{name}:external_symbol",
        edge_type="imports", line=1, origin=language, origin_run_id="run:t",
    )


def _dropped(symbols: list[Symbol], edges: list[Edge], detected: set[str],
             contexts: list[UsageContext] | None = None) -> set[str]:
    markers = {s.id: s.name for s in symbols if s.language is None}
    gone = drop_unevidenced_route_markers(symbols, edges, contexts or [], detected)
    return {f"{markers[i]}@{i.split(':')[1]}" for i in gone}


class TestConventionLanguages:
    def test_a_ruby_dsl_route_without_a_ruby_web_framework_is_dropped(self) -> None:
        m = _marker("ruby", "rb/dsl.rb")
        assert _dropped([m], [], set()) == {"GET /x@rb/dsl.rb"}

    @pytest.mark.parametrize("framework", ["rails", "sinatra", "hanami"])
    def test_a_declared_ruby_web_framework_keeps_it(self, framework: str) -> None:
        m = _marker("ruby", "config/routes.rb")
        assert _dropped([m], [], {framework}) == set()

    def test_a_framework_of_another_language_does_not(self) -> None:
        m = _marker("php", "routes/web.php")
        assert _dropped([m], [], {"rails", "express"}) == {"GET /x@routes/web.php"}

    def test_laravel_keeps_a_route_facade_call(self) -> None:
        m = _marker("php", "routes/web.php")
        assert _dropped([m], [], {"laravel"}) == set()

    def test_a_route_facade_call_is_laravel_s(self) -> None:
        """``Route::get(...)`` is Laravel's facade: another PHP framework
        declared is not its evidence."""
        m = _marker("php", "routes/web.php")
        assert _dropped([m], [], {"slim", "cakephp"}) == {"GET /x@routes/web.php"}

    def test_a_routes_file_is_play_s_not_spring_s(self) -> None:
        m = _marker("scala", "conf/routes")
        assert _dropped([m], [], {"spring-boot"}) == {"GET /x@conf/routes"}

    def test_a_play_routes_file_takes_play(self) -> None:
        """``conf/routes`` is no Scala file: Play's declaration is the
        evidence."""
        m = _marker("scala", "conf/routes")
        assert _dropped([m], [], set()) == {"GET /x@conf/routes"}
        assert _dropped([m], [], {"play"}) == set()


class TestImportLanguages:
    def test_a_javascript_get_call_in_a_file_without_a_server_import(self) -> None:
        f = _file("javascript", "src/cache.js")
        m = _marker("javascript", "src/cache.js")
        assert _dropped([f, m], [_imports(f, "javascript", "lodash")], {"express"}) == {
            "GET /x@src/cache.js",
        }

    def test_an_express_import_keeps_it(self) -> None:
        f = _file("javascript", "src/app.js")
        m = _marker("javascript", "src/app.js")
        assert _dropped([f, m], [_imports(f, "javascript", "express")], set()) == set()

    def test_a_typescript_file_takes_the_javascript_servers(self) -> None:
        f = _file("typescript", "src/app.ts")
        m = _marker("typescript", "src/app.ts")
        assert _dropped([f, m], [_imports(f, "typescript", "@koa/router")], set()) == set()

    def test_a_javascript_route_file_reaches_express_through_its_app_module(self) -> None:
        app = _file("javascript", "src/app.js")
        routes = _file("javascript", "src/routes.js")
        m = _marker("javascript", "src/routes.js")
        edges = [_imports(app, "javascript", "express"),
                 _imports(routes, "javascript", "./app")]
        assert _dropped([app, routes, m], edges, set()) == set()

    def test_a_react_router_element_needs_react_router(self) -> None:
        """``<Route path="/x" element={<X/>}/>`` is a client route of the
        router the file imports; a ``Route`` element of the app's own is
        none."""
        f = _file("typescript", "src/App.tsx")
        m = _marker("typescript", "src/App.tsx")
        own = [_imports(f, "typescript", "./components/Route")]
        assert _dropped([f, m], own, set()) == {"GET /x@src/App.tsx"}
        rr = [_imports(f, "typescript", "react-router-dom", "Route")]
        assert _dropped([f, m], rr, set()) == set()

    def test_a_go_package_importing_net_http_keeps_it(self) -> None:
        main = _file("go", "srv/main.go")
        routes = _file("go", "srv/routes.go")
        m = _marker("go", "srv/routes.go")
        assert _dropped([main, routes, m], [_imports(main, "go", "net/http")], set()) == set()

    def test_a_go_package_with_no_server_import_drops_it(self) -> None:
        f = _file("go", "pkg/k8s/client.go")
        m = _marker("go", "pkg/k8s/client.go")
        edges = [_imports(f, "go", "sigs.k8s.io/controller-runtime/pkg/client")]
        assert _dropped([f, m], edges, {"gin"}) == {"GET /x@pkg/k8s/client.go"}

    def test_a_python_route_follows_the_registering_callee(self) -> None:
        """``from .extensions import api`` then ``api.add_resource(...)``:
        the callee's root is followed to the module that imports
        flask_restful."""
        ext = _file("python", "app/extensions.py")
        routes = _file("python", "app/routes.py")
        m = _marker("python", "app/routes.py", line=5)
        ctx = UsageContext.create(
            kind="call", context_name="api.add_resource", position="resource_class",
            path="app/routes.py", span=Span(5, 5, 0, 9), symbol_ref=None,
            metadata={"route_path": "/x"},
        )
        edges = [_imports(ext, "python", "flask_restful", "Api"),
                 _imports(routes, "python", "app/extensions.py", "api")]
        assert _dropped([ext, routes, m], edges, set(), [ctx]) == set()
        other = [edges[0], _imports(routes, "python", "app/extensions.py", "db")]
        assert _dropped([ext, routes, m], other, set(), [ctx]) == {"GET /x@app/routes.py"}

    @pytest.mark.parametrize(("module", "kept"), [
        ("flask_restful", True), ("flask_restx", True), ("flask", False),
        ("aiohttp.web", False),
    ])
    def test_an_add_resource_route_needs_flask_restful(
        self, module: str, kept: bool,
    ) -> None:
        """``api.add_resource(Users, '/users')`` is flask-restful's
        registration (and its fork flask-restx's): another web framework in
        the file is not its evidence."""
        f = _file("python", "app.py")
        m = _marker("python", "app.py", line=7)
        ctx = UsageContext.create(
            kind="call", context_name="api.add_resource", position="resource_class",
            path="app.py", span=Span(7, 7, 0, 9), symbol_ref=None,
            metadata={"route_path": "/x"},
        )
        got = _dropped([f, m], [_imports(f, "python", module, "Api")], {"flask"}, [ctx])
        assert got == (set() if kept else {"GET /x@app.py"})

    def test_a_python_route_with_no_callee_needs_the_file_import(self) -> None:
        ext = _file("python", "app/extensions.py")
        routes = _file("python", "app/routes.py")
        m = _marker("python", "app/routes.py")
        edges = [_imports(ext, "python", "flask_restful", "Api"),
                 _imports(routes, "python", "app/extensions.py", "api")]
        assert _dropped([ext, routes, m], edges, set()) == {"GET /x@app/routes.py"}


class TestWhatIsNotAsked:
    def test_a_marker_that_names_its_framework_stays(self) -> None:
        """Starlette's marker is minted only for a Route imported from
        starlette, and says so."""
        m = _marker("python", "app.py", framework="starlette")
        assert _dropped([m], [], set()) == set()

    def test_a_marker_with_a_gated_framework_concept_stays(self) -> None:
        m = _marker("ruby", "config/routes.rb")
        m.meta["concepts"] = [{"concept": "route", "framework": "rails"}]
        assert _dropped([m], [], set()) == set()

    def test_a_fabricated_marker_with_no_host_language_stays(self) -> None:
        """A gRPC route is made from a service definition, not found in a
        host file."""
        m = make_route_symbol(
            language="grpc", path="api.proto", span=Span(1, 1, 0, 0), method="RPC",
            route_path="/pkg.Svc/Call", origin="grpc-linker", origin_run_id="run:t",
            protocol_origin="grpc",
        )
        assert _dropped([m], [], set()) == set()

    def test_a_marker_of_no_language_has_no_framework_to_show(self) -> None:
        m = _marker("unknown", "x/routes")
        assert _dropped([m], [], {"rails", "express"}) == {"GET /x@x/routes"}

    def test_symbols_that_are_not_markers_are_untouched(self) -> None:
        f = _file("ruby", "lib/a.rb")
        assert drop_unevidenced_route_markers([f], [], [], set()) == set()


def test_the_server_frameworks_of_a_language() -> None:
    ids, modules = server_frameworks(frozenset({"go"}))
    assert "go-web" in ids and "net/http" in modules and "github.com/gin-gonic/gin" in modules
    ids, modules = server_frameworks(frozenset({"javascript", "typescript"}))
    assert {"express", "koa"} <= ids and {"express", "@koa/router"} <= modules
    ids, _ = server_frameworks(frozenset({"ruby"}))
    assert {"rails", "sinatra", "hanami", "grape"} <= ids
    ids, _ = server_frameworks(frozenset({"python"}))
    assert {"django", "flask", "flask-restful"} <= ids and "celery" not in ids


def test_the_pipeline_drops_a_ruby_route_in_a_repository_without_rails(
    tmp_path: Path,
) -> None:
    """Through the CLI: ``get '/x' do`` in a repository that declares no
    Ruby web framework is no HTTP route, and with sinatra declared it is."""
    from hypergumbo_core.cli import run_behavior_map

    (tmp_path / "dsl.rb").write_text("get '/x' do\n  1\nend\n")
    out = tmp_path / "out.json"
    import json

    run_behavior_map(tmp_path, out, budgets="none", include_sketch_precomputed=False,
                     enable_handler_slices=False)
    routes = [n for n in json.loads(out.read_text())["nodes"]
              if (n.get("meta") or {}).get("framework_role") == "route"]
    assert routes == []
    (tmp_path / "Gemfile").write_text("source 'https://rubygems.org'\ngem 'sinatra'\n")
    run_behavior_map(tmp_path, out, budgets="none", include_sketch_precomputed=False,
                     enable_handler_slices=False)
    routes = [n for n in json.loads(out.read_text())["nodes"]
              if (n.get("meta") or {}).get("framework_role") == "route"]
    assert [n["name"] for n in routes] == ["GET /x"]
