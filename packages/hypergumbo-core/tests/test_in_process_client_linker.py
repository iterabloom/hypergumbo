# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/in_process_client.py
"""A test that calls the app through its test client is linked to the handler.

``client = TestClient(app); client.post("/api/orders")`` gave no edge: the
stub names a method of a library class, and the HTTP linker reads neither test
files nor a client held in a variable. The handler was "untested" and its
reverse slice did not reach the test.

One tree holds every shape, surveyed once with the real analyzers; the other
tests make the linker's input by hand where a survey does not give it.
A client that reaches the test through a pytest fixture is read through the
fixture pytest would choose.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.identity_schemes import STABLE_ID_PREFIX
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers.in_process_client import PASS_ID, link_in_process_client
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_core.pass_silence import CANDIDATES_UNRESOLVED
from hypergumbo_core.reach_by_tests import tests_reaching

_TREE = {
    "requirements.txt": "fastapi\nflask\ndjango\nhttpx\n",
    "app/__init__.py": "",
    "app/main.py": '''\
from fastapi import FastAPI

app = FastAPI()


@app.post("/api/orders")
def create_order(body: dict):
    return save(body)


@app.get("/api/orders")
def list_orders():
    return []


@app.get("/api/orders/{oid}")
def read_order(oid: int):
    return {"id": oid}


@app.get("/twice")
def first():
    return 1


def save(body):
    return body
''',
    "app/second.py": '''\
from fastapi import FastAPI

app = FastAPI()


@app.get("/twice")
def second():
    return 2
''',
    "app/pages.py": '''\
from starlette.applications import Starlette
from starlette.endpoints import HTTPEndpoint
from starlette.routing import Route


class Page(HTTPEndpoint):
    async def get(self, request):
        return None


pages = Starlette(routes=[Route("/pages/{slug}", Page)])
''',
    "site/urls.py": '''\
from django.urls import path
from site import views

urlpatterns = [
    path("health/", views.health),
    path("things/<int:pk>/", views.ThingView.as_view()),
    path("both/", views.both),
]
''',
    "site/views.py": '''\
from django.views import View
from rest_framework.decorators import api_view


def health(request):
    return None


@api_view(["GET"])
def both(request):
    return None


class ThingView(View):
    def get(self, request, pk):
        return None
''',
    "web/server.js": '''\
const express = require('express');
const app = express();
app.get('/js/only', function jsOnly(req, res) { res.json({}); });
''',
    "tests/test_module.py": '''\
import requests
from fastapi.testclient import TestClient as Browser

from app.main import app
from app.store import make_store

client = Browser(app)
store = make_store()
ORDERS = "/api/orders"


def test_module_level():
    assert client.post("/api/orders", json={}).status_code == 200


def test_two_requests():
    client.get("/api/orders")
    client.get("/api/orders/7")


def test_urls():
    oid = 3
    client.get(f"/api/orders/{oid}?full=1")
    client.post(url=ORDERS)


def test_url_added():
    client.get("/api/orders/" + str(4))


def test_url_absolute():
    client.get("http://testserver/api/orders/5")


def test_url_not_read(url, query):
    client.get(url)
    client.get(f"/api/orders{query}")
    client.get(app.url_path_for("list_orders"))
    client.get()


def test_no_such_route():
    client.delete("/api/orders/7")


def test_two_apps():
    client.get("/twice")


def test_other_language():
    client.get("/js/only")


def test_store():
    store.get("/api/orders")


def test_network():
    requests.Session().get("/api/orders")


def test_a_route_in_a_string():
    assert "client.post('/api/orders')"
''',
    "app/store.py": '''\
def make_store():
    return {}
''',
    "tests/test_local.py": '''\
from django.test import Client
from starlette.testclient import TestClient

from app.main import app


def test_local():
    c = TestClient(app)
    c.post("/api/orders")


def test_with():
    with TestClient(app) as c:
        c.post("/api/orders")


def test_annotated(tc: TestClient):
    tc.post("/api/orders")


def test_chained():
    TestClient(app).post("/api/orders")


def test_flask():
    c = app.test_client()
    c.post("/api/orders")


def test_untyped(client):
    client.post("/api/orders")


def test_django():
    c = Client()
    c.get("/health/")


def test_class_based_view():
    c = Client()
    c.get("/things/3/")


def test_class_based_view_without_the_method():
    c = Client()
    c.delete("/things/3/")


def test_starlette_endpoint_class():
    TestClient(app).get("/pages/about")


def test_handler_found_through_the_route():
    c = Client()
    c.get("/both/")
''',
    "tests/conftest.py": '''\
import httpx
import pytest
import pytest_asyncio
from fastapi.testclient import TestClient

from app.main import app
from app.store import make_store


@pytest.fixture
def given():
    return TestClient(app)


@pytest.fixture
def yielded():
    with TestClient(app) as c:
        yield c


@pytest.fixture
def held():
    c: TestClient = TestClient(app)
    c.headers["x"] = "y"
    return c


@pytest.fixture
def flask_given():
    return app.test_client()


@pytest_asyncio.fixture
async def ac():
    async with httpx.AsyncClient(app=app) as c:
        yield c


@pytest.fixture(name="named")
def _named():
    return TestClient(app)


@pytest.fixture
def signed_in(given):
    given.post("/api/orders")
    return given


@pytest.fixture
def store():
    return make_store()


@pytest.fixture
def network():
    return httpx.Client()


@pytest.fixture
def either(request):
    if request.param:
        return TestClient(app)
    return make_store()


@pytest.fixture
def rebound():
    c = TestClient(app)
    c = make_store()
    return c


@pytest.fixture
def unpacked():
    c, _other = make_store(), 1
    return c


@pytest.fixture
def nothing():
    pass


@pytest.fixture
def left(right):
    return right


@pytest.fixture
def right(left):
    return left


@pytest.fixture
def near():
    return TestClient(app)


@pytest.fixture
def replaced():
    return TestClient(app)


@pytest.fixture
def subscripted():
    return [TestClient(app)][0]


@pytest.fixture
def with_a_function_inside():
    def make():
        return make_store()
    return TestClient(app)
''',
    "tests/deep/test_fixtures.py": '''\
import httpx
import pytest

from app.store import make_store


@pytest.fixture
def near():
    return make_store()


@pytest.fixture
def replaced(replaced):
    replaced.headers["x"] = "y"
    return replaced


def test_given(given):
    given.post("/api/orders")


def test_yielded(yielded):
    yielded.post("/api/orders")


def test_held(held):
    held.post("/api/orders")


def test_flask_given(flask_given):
    flask_given.post("/api/orders")


async def test_async(ac: httpx.AsyncClient):
    await ac.post("/api/orders")


def test_named(named):
    named.post("/api/orders")


def test_signed_in(signed_in):
    signed_in.get("/api/orders")


def test_replaced(replaced):
    replaced.post("/api/orders")


def test_with_a_function_inside(with_a_function_inside):
    with_a_function_inside.post("/api/orders")


class TestInAClass:
    def test_method(self, given):
        given.post("/api/orders")


def test_given_a_store(store):
    store.post("/api/orders")


def test_given_a_network_client(network):
    network.post("/api/orders")


def test_given_either(either):
    either.post("/api/orders")


def test_given_rebound(rebound):
    rebound.post("/api/orders")


def test_given_unpacked(unpacked):
    unpacked.post("/api/orders")


def test_given_nothing(nothing):
    nothing.post("/api/orders")


def test_given_a_circle(left):
    left.post("/api/orders")


def test_given_an_element(subscripted):
    subscripted.post("/api/orders")


def test_nearest_wins(near):
    near.post("/api/orders")


@pytest.mark.parametrize("given, n", [(make_store(), 1)])
def test_parametrized(given, n):
    given.post("/api/orders")


def test_rebinds_its_parameter(given):
    given = make_store()
    given.post("/api/orders")


def test_not_the_parameter(given):
    make_store().post("/api/orders")


def test_a_plugins_fixture(given, client):
    client.post("/api/orders")


def helper(given):
    given.post("/api/orders")
''',
    "tests/test_httpx.py": '''\
import httpx
from httpx import ASGITransport

from app.main import app

transport = ASGITransport(app=app)


async def test_httpx_app():
    async with httpx.AsyncClient(app=app) as ac:
        await ac.post("/api/orders")


async def test_httpx_transport():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as ac:
        await ac.post("/api/orders")


async def test_httpx_transport_by_name():
    async with httpx.AsyncClient(transport=transport) as ac:
        await ac.post("/api/orders")
''',
    "tests/test_httpx_network.py": '''\
import httpx

from app.main import app


def test_httpx_beside_a_network_client():
    with httpx.Client(app=app) as c:
        c.post("/api/orders")


def test_httpx_network():
    with httpx.Client(timeout=3) as c:
        c.post("/api/orders")
''',
}


@pytest.fixture(scope="module")
def surveyed(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    root = tmp_path_factory.mktemp("tree")
    for name, text in _TREE.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    out = root.parent / f"{root.name}.json"
    run_behavior_map(repo_root=root, out_path=out, include_sketch_precomputed=False,
                     progress=False, enable_handler_slices=False)
    return dict(json.loads(out.read_text()))


def _made(surveyed: dict[str, Any], caller: str) -> list[str]:
    """The handlers the pass links ``caller`` to, by name."""
    names = {node["id"]: node["name"] for node in surveyed["nodes"]}
    return sorted(
        names[edge["dst"]] for edge in surveyed["edges"]
        if PASS_ID in edge["origin"] and names[edge["src"]] == caller
    )


@pytest.mark.parametrize(("caller", "handlers"), [
    ("test_module_level", ["create_order"]),
    ("test_two_requests", ["list_orders", "read_order"]),
    ("test_urls", ["create_order", "read_order"]),
    ("test_url_added", ["read_order"]),
    ("test_url_absolute", ["read_order"]),
    ("test_local", ["create_order"]),
    ("test_with", ["create_order"]),
    ("test_annotated", ["create_order"]),
    ("test_chained", ["create_order"]),
    ("test_flask", ["create_order"]),
    ("test_httpx_app", ["create_order"]),
    ("test_httpx_transport", ["create_order"]),
    ("test_httpx_transport_by_name", ["create_order"]),
    ("test_django", ["health"]),
    ("test_class_based_view", ["ThingView.get"]),
    ("test_starlette_endpoint_class", ["Page.get"]),
    ("test_handler_found_through_the_route", ["both"]),
    ("test_given", ["create_order"]),
    ("test_yielded", ["create_order"]),
    ("test_held", ["create_order"]),
    ("test_flask_given", ["create_order"]),
    ("test_async", ["create_order"]),
    ("test_named", ["create_order"]),
    ("signed_in", ["create_order"]),  # a fixture makes requests too
    ("test_signed_in", ["list_orders"]),
    ("test_replaced", ["create_order"]),
    ("test_with_a_function_inside", ["create_order"]),
    ("TestInAClass.test_method", ["create_order"]),
])
def test_a_request_is_linked_to_its_handler(
        surveyed: dict[str, Any], caller: str, handlers: list[str]) -> None:
    assert _made(surveyed, caller) == handlers


@pytest.mark.parametrize("caller", [
    "test_untyped",  # a parameter of no known type, whatever its name
    "test_store",  # a key-value read
    "test_network",
    "test_httpx_network",
    "test_httpx_beside_a_network_client",  # one file, both kinds
    "test_url_not_read",
    "test_no_such_route",
    "test_two_apps",  # two handlers serve the path
    "test_other_language",  # the client runs a Python application
    "test_class_based_view_without_the_method",
    "test_a_route_in_a_string",
    "test_given_a_store",
    "test_given_a_network_client",
    "test_given_either",  # a client on one branch only
    "test_given_rebound",
    "test_given_unpacked",
    "test_given_nothing",
    "test_given_a_circle",
    "test_given_an_element",
    "test_nearest_wins",  # the file's own fixture, not the conftest's
    "test_parametrized",
    "test_rebinds_its_parameter",
    "test_not_the_parameter",
    "test_a_plugins_fixture",  # no fixture of the tree has the name
    "helper",  # pytest gives it nothing
])
def test_what_is_not_known_is_not_linked(surveyed: dict[str, Any], caller: str) -> None:
    assert _made(surveyed, caller) == []


def test_the_handler_and_what_it_calls_are_reached_by_the_test(surveyed: dict[str, Any]) -> None:
    """The edge is one ``test-coverage`` walks: from the test, to the handler."""
    names = {node["id"]: node["name"] for node in surveyed["nodes"]}
    _tests, _targets, reached = tests_reaching(surveyed["nodes"], surveyed["edges"])
    by_name = {names[target]: {names[t] for t in tests} for target, tests in reached.items()}
    assert "test_module_level" in by_name["create_order"]
    assert "test_module_level" in by_name["save"]
    assert "test_module_level" not in by_name["read_order"]


def test_the_edge_says_what_it_is(surveyed: dict[str, Any]) -> None:
    (edge,) = [
        e for e in surveyed["edges"]
        if PASS_ID in e["origin"] and "test_module_level" in e["src"]
    ]
    assert (edge["type"], edge["line"]) == ("calls", 13)
    assert (edge["meta"]["protocol"], edge["meta"]["url_path"]) == ("http", "/api/orders")
    stub, handler = edge["derived_from"]
    (consumed,) = [e for e in surveyed["edges"] if e["id"] == stub]
    assert consumed["src"] == edge["src"] and handler == edge["dst"]


# ── input a survey does not give ─────────────────────────────────────

def _symbol(name: str, path: str, **meta: Any) -> Symbol:
    return Symbol(
        id=f"python:{path}:1-2:{name}:function", name=name, kind="function", path=path,
        span=Span(start_line=1, start_col=0, end_line=2, end_col=0), language="python",
        stable_id=f"{STABLE_ID_PREFIX}{name}", meta=meta,
    )


_HANDLER = _symbol(
    "create", "app.py", concepts=[{"concept": "route", "path": "/orders", "method": "POST"}])


def _stub(caller: str, receiver: str, **meta: Any) -> Edge:
    return Edge.create(
        src=caller, dst=f"python:{receiver}:0-0:post:unresolved", edge_type="calls", line=2,
        confidence=0.5, origin="python", origin_run_id="r", evidence_type="ast_call_direct",
        is_resolved=False, meta=meta,
    )


def _link(root: Path, symbols: list[Symbol], edges: list[Edge]) -> tuple[list[str], str]:
    result = link_in_process_client(LinkerContext(repo_root=root, symbols=symbols, edges=edges))
    assert result.run is not None
    return [edge.dst for edge in result.edges], result.run.silence_reason


_CODE = 'def test_it(c):\n    c.post("/orders")\n'


def test_a_stub_whose_source_can_be_read_is_linked(tmp_path: Path) -> None:
    """The control of the three below."""
    (tmp_path / "test_a.py").write_text(_CODE)
    test = _symbol("test_it", "test_a.py")
    stub = _stub(test.id, "django.test.Client", callee_token=[2, 6])
    assert _link(tmp_path, [test, _HANDLER], [stub])[0] == [_HANDLER.id]


@pytest.mark.parametrize("code", [None, "def test_it(c:\n", 'def test_it(c):\n    c["post"]("/orders")\n'])
def test_a_call_that_is_not_in_the_file_is_not_linked(tmp_path: Path, code: str | None) -> None:
    """The file is gone, no longer parses, or has no such call at the token."""
    if code is not None:
        (tmp_path / "test_a.py").write_text(code)
    test = _symbol("test_it", "test_a.py")
    stub = _stub(test.id, "django.test.Client", callee_token=[2, 6])
    assert _link(tmp_path, [test, _HANDLER], [stub])[0] == []


def test_a_stub_with_no_token_or_no_caller_is_not_linked(tmp_path: Path) -> None:
    (tmp_path / "test_a.py").write_text(_CODE)
    test = _symbol("test_it", "test_a.py")
    stubs = [
        _stub(test.id, "django.test.Client"),
        _stub("python:gone.py:1-2:gone:function", "django.test.Client", callee_token=[2, 6]),
    ]
    assert _link(tmp_path, [test, _HANDLER], stubs)[0] == []


def test_a_tree_with_no_such_call_reads_no_file(tmp_path: Path) -> None:
    """The run is left to say it had no candidate file."""
    assert _link(tmp_path, [_HANDLER], []) == ([], "")


def test_a_repositorys_own_test_client_function_is_not_flasks(tmp_path: Path) -> None:
    """``test_client()`` is Flask's method only where the tree declares none."""
    (tmp_path / "test_a.py").write_text(_CODE)
    test = _symbol("test_it", "test_a.py")
    stub = _stub(test.id, "external", callee_token=[2, 6], receiver_produced_by="test_client")
    assert _link(tmp_path, [test, _HANDLER], [stub])[0] == [_HANDLER.id]
    asked_for = _symbol("test_client", "conftest.py", concepts=[{"concept": "test_fixture"}])
    assert _link(tmp_path, [test, _HANDLER, asked_for], [stub])[0] == [_HANDLER.id]
    own = _symbol("test_client", "helpers.py")
    assert _link(tmp_path, [test, _HANDLER, own], [stub])[0] == []


def test_two_fixtures_of_one_name_are_not_told_apart(tmp_path: Path) -> None:
    code = (
        "from django.test import Client\n\n\n"
        "def c():\n    return Client()\n\n\n"
        'def test_it(c):\n    c.post("/orders")\n'
    )
    (tmp_path / "test_a.py").write_text(code)

    def at(line: int, name: str, **meta: Any) -> Symbol:
        return Symbol(
            id=f"python:test_a.py:{line}-{line + 1}:{name}:function", name=name,
            kind="function", path="test_a.py", language="python",
            span=Span(start_line=line, start_col=0, end_line=line + 1, end_col=0),
            stable_id=f"{STABLE_ID_PREFIX}{name}{line}", meta=meta,
        )

    fixture = {"concepts": [{"concept": "test_fixture"}]}
    test = at(8, "test_it", concepts=[{"concept": "test_function"}], parameters=[{"name": "c"}])
    stub = _stub(test.id, "external", callee_token=[9, 6])
    one, gone = at(4, "c", **fixture), at(2, "c", **fixture)
    assert _link(tmp_path, [test, one, _HANDLER], [stub])[0] == [_HANDLER.id]
    assert _link(tmp_path, [test, one, gone, _HANDLER], [stub])[0] == []
    # A fixture whose function is not where the graph says is not read.
    assert _link(tmp_path, [test, gone, _HANDLER], [stub])[0] == []


def test_a_request_no_handler_answers_is_stated(tmp_path: Path) -> None:
    (tmp_path / "test_a.py").write_text(_CODE)
    test = _symbol("test_it", "test_a.py")
    stub = _stub(test.id, "django.test.Client", callee_token=[2, 6])
    assert _link(tmp_path, [test], [stub]) == ([], CANDIDATES_UNRESOLVED)
