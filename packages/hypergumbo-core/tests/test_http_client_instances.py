# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/_http_client_instances.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/_client_source.py
"""A request made through a client object is linked to the handler that answers it.

``const api = axios.create({baseURL: '/api'}); api.get('/orders')`` gave no
edge: the HTTP linker read a call only on the library's own name. One tree
holds every form, surveyed once with the real analyzers. The comment that ends
a line names the call on it: ``LINKED`` says which handler each reaches, and
every other name is a control, the same method on an object of another origin
or on one whose origin the code does not settle.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.identity_schemes import STABLE_ID_PREFIX
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers._http_client_instances import ClientInstances
from hypergumbo_core.linkers.registry import LinkerContext

_API = '''\
from fastapi import FastAPI
app = FastAPI()
@app.get("/api/orders")
def list_orders(): return []
@app.post("/api/orders")
def create_order(body: dict): return body
@app.get("/api/orders/{order_id}")
def get_order(order_id: int): return {}
@app.delete("/api/orders/{order_id}")
def delete_order(order_id: int): return {}
@app.get("/orders")
def root_orders(): return []
@app.get("/api/{section}")
def any_section(section: str): return {}
'''

_WEB = {
    "web/api.ts": '''\
import axios, { AxiosInstance } from 'axios';
import { BASE, moving } from './config';
import { Cache } from './cache';
const HERE = '/api';
export const api = axios.create({ baseURL: '/api' });
export const bare = axios.create({
  timeout: 5,
  baseURL: 'http://localhost:8000/',
});
export const plain = axios.create();
export const named: AxiosInstance = axios.create({ baseURL: HERE });
export const imported = axios.create({ baseURL: BASE });
export const fromEnv = axios.create({ baseURL: import.meta.env.VITE_API_URL });
export const slashed = axios.create({ baseURL: `${moving}/` });
export const spreadLast = axios.create({ baseURL: '/api', ...moving });
export const spreadFirst = axios.create({ ...moving, baseURL: '/api' });
export const passed = axios.create(moving);
export const joined = axios.create({ baseURL: HERE + '/orders' });
export const repointed = axios.create({ baseURL: '/nowhere' });
repointed.defaults.baseURL = moving;
export const cache = new Cache();
export const either = moving ? axios.create({ baseURL: '/api' }) : cache;
export let twice = axios.create({ baseURL: '/api' });
twice = cache;
''',
    "web/config.ts": "export const BASE = '/api';\nexport let moving = window.base;\n",
    "web/cache.ts": "export class Cache { get(k: string) { return k; } post(k: string, v: object) {} }\n",
    "web/request.js": '''\
import axios from 'axios';
const service = axios.create({ baseURL: '/api' });
export default service;
''',
    "web/anonymous.ts": "import axios from 'axios';\nexport default axios.create({ baseURL: '/api' });\n",
    "web/nothing.ts": "export default { get(k) { return k; } };\n",
    "web/common.js": "const axios = require('axios');\nmodule.exports = axios.create({ baseURL: '/api' });\n",
    "web/index.ts": "export * from './api';\nexport { default as service } from './request';\n",
    "web/orders.ts": '''\
import http, { AxiosInstance } from 'axios';
import axios from 'axios';
import request from './request';
import anonymous from './anonymous';
import nothing from './nothing';
import { service, api as again } from './index';
import {
  api, bare, plain, named, imported, fromEnv, slashed, spreadLast, spreadFirst,
  passed, joined, repointed, cache, either, twice,
} from './api';
const ORDERS = '/orders';
export function calls(id: string, extra: string, url: string, given, typed: AxiosInstance) {
  axios.get(`/api/orders/${id}`); // scan
  api.get(`/orders/${id}`); // base
  api.get<Order[]>('orders'); // type_argument
  api
    .post('/orders', {}); // next_line
  api.get(ORDERS); // constant_url
  api.get('/orders/' + id); // sum
  api.get('/orders?of=' + id); // query
  api.get(`/orders${extra}`); // tail
  bare.post('/api/orders', {}); // host
  plain.delete(`/api/orders/${id}`); // no_base
  named.get('/orders'); // base_constant
  imported.get('/orders'); // base_imported
  fromEnv.get('/api/orders'); // base_unknown
  slashed.get('api/orders'); // base_unknown_slash
  spreadLast.get('/api/orders'); // spread_last
  spreadFirst.get('/orders'); // spread_first
  passed.get('/api/orders'); // options_unread
  joined.get(`/${id}`); // base_sum
  joined.get(''); // empty_url
  repointed.get('/api/orders'); // defaults_changed
  api.get('http://other/orders'); // absolute_ignores_base
  request.get('/orders'); // default_import
  request({ url: '/orders', method: 'post' }); // instance_called
  service.get('/orders'); // barrel
  again.get('/orders'); // renamed
  anonymous.get('/orders'); // anonymous_default
  api.request({ method: 'POST', url: '/orders' }); // instance_request
  api.request({ method: 'DELETE', url: `/orders/${id}`, baseURL: '/nowhere' }); // request_base
  http.get<Order>('/api/orders'); // library_renamed
  typed.get('/api/orders'); // declared_type
  axios({ method: 'post', url: '/api/orders', data: {} }); // config
  axios<Order>({ url: '/api/orders' }); // config_default_method
  axios('/api/orders', { method: 'POST' }); // config_url_first
  axios.request({ method: 'POST', url: '/api/orders' }); // config_request
  axios({ method: given, url: '/api/orders' }); // no_method_of_two
  axios(given); // no_config_variable
  axios({ ...given }); // no_config_spread
  api.get(url); // no_url
  api.get(`${url}/orders`); // no_url_start
  api.get(given ? '/orders' : url); // no_url_choice
  api.get(...given); // no_url_spread
  plain.get(`/${id}`); // no_literal_part
  cache.get('/api/orders'); // no_cache
  nothing.get('/api/orders'); // no_default_object
  either.get('/orders'); // no_condition
  twice.get('/orders'); // no_rebound
  given.get('/api/orders'); // no_untyped_parameter
  unknown.get('/api/orders'); // no_unknown
}
export function shadowed(api) {
  api.get('/orders'); // no_shadowed
}
''',
    "web/local.ts": '''\
import axios from 'axios';
const inner = axios.create({ baseURL: '/api' });
const _axios = axios.create({ baseURL: '/api' });
const chained = axios.create({ baseURL: '/api' }).extend(inner);
class Orders {
  private field = axios.create({ baseURL: '/api' });
  constructor(other) { this.made = axios.create({ baseURL: '/api' }); this.other = other; this.two = axios.create(); this.two = other; }
  load() {
    inner.get('/orders'); // same_file
    _axios.get('/orders'); // named_as_the_scan_reads
    chained.get('/orders'); // no_chained
    this.field.get('/orders'); // field
    this.made.get('/orders'); // field_assigned
    this.other.get('/api/orders'); // no_field
    this.two.get('/api/orders'); // no_field_twice
    this.made.nested.get('/api/orders'); // no_deeper
  }
  held() {
    const here = axios.create({ baseURL: '/api' });
    here.get('/orders'); // local
    here.post; here.get; // no_call
    const again = axios.create({ baseURL: '/api' });
    again.get('/orders'); // made_alike
    const differs = axios.create({ baseURL: '/api' });
    differs.get('/orders'); // no_made_differently
  }
  more() {
    const again = axios.create({ baseURL: '/api' });
    again.post('/orders'); // made_alike_again
    const differs = axios.create({ baseURL: '/nowhere' });
    differs.get('/orders'); // no_made_differently_either
  }
}
''',
    "web/common_use.js": "const common = require('./common');\nfunction f() {\n  common.get('/orders'); // commonjs\n}\n",
    "ng/orders.service.ts": '''\
import { HttpClient } from '@angular/common/http';
import { inject } from '@angular/core';
import { Store } from './store';
export class OrdersService {
  private readonly injected = inject(HttpClient);
  private readonly store = inject(Store);
  private readonly path = '/api/orders';
  private moved = '/api/orders';
  constructor(private http: HttpClient, private kv: Store) { this.moved = kv.path; }
  load(id: string) {
    this.http.get(`/api/orders/${id}`); // angular
    this.http.post<object>('/api/orders', {}); // angular_type_argument
    this.http
      .get<Array<Map<string, number>>>('/api/orders') // angular_next_line
      .pipe(x);
    this.injected.get('/api/orders'); // angular_inject
    this.http.get(this.path); // angular_field_url
    this.http.delete(`${this.path}/${id}`); // angular_field_slot
    this.http.get(this.moved); // no_field_moved
    this.kv.get('/api/orders'); // no_store
    this.store.get('/api/orders'); // no_injected_store
  }
}
export function byParameter(http: HttpClient) {
  return http.get('/api/orders'); // angular_parameter
}
''',
    "ng/other.ts": '''\
import { HttpClient } from './own';
export class Other {
  constructor(private http: HttpClient) {}
  load() {
    this.http.get('/api/orders'); // no_own_httpclient
  }
}
''',
    "ng/own.ts": "export class HttpClient { constructor(public x) {} }\n",
    "ng/store.ts": "export class Store { path = ''; }\n",
}

_PYTHON = {
    "client/calls.py": '''\
import aiohttp
import httpx
import requests
from requests import Session
from .shared import store

BASE = "http://orders"
session = requests.Session()
older = requests.session()
module_httpx = httpx.Client(base_url="http://orders/api/")
unsettled = requests.Session()
unsettled = store


def takes(typed: requests.Session, typed_httpx: httpx.Client, untyped, oid):
    session.post(f"{BASE}/api/orders", json={})  # py_module
    older.get("http://orders/api/orders")  # py_factory
    module_httpx.get("/orders")  # py_module_httpx
    session.get("/api/orders/" + oid)  # py_sum
    session.get(f"{untyped}/api/orders")  # py_unknown_host
    session.request("POST", BASE + "/api/orders")  # py_request
    session.request(method="POST", url="/api/orders")  # py_request_keywords
    session.request(oid, "/api/orders")  # no_py_method_of_two
    session.get(url="/api/orders")  # py_keyword
    typed.get("/api/orders")  # py_parameter
    typed_httpx.get("/api/orders")  # py_parameter_httpx
    requests.Session().get("/api/orders")  # py_inline
    httpx.Client(base_url="http://orders/api").get("/orders")  # py_inline_httpx
    session.get(oid)  # no_py_url
    session.get()  # no_py_argument
    untyped.get("/api/orders")  # no_py_untyped
    store.get("/api/orders")  # no_py_store
    unsettled.get("/api/orders")  # no_py_rebound


def local(oid):
    s = Session()
    s.delete(f"http://orders/api/orders/{oid}")  # py_local
    with httpx.Client(base_url="http://orders/api") as c:
        c.post("/orders", json={})  # py_with_base
        c.get("http://other/orders")  # py_absolute
    with httpx.Client() as d:
        d.get("http://orders/api/orders")  # py_with
    with httpx.Client(base_url=oid) as e:
        e.get("/api/orders")  # py_base_unknown


def in_process(app):
    with httpx.Client(app=app, base_url="http://orders") as c:
        c.get("/api/orders")  # no_py_in_process


def two(oid):
    c = httpx.Client(base_url="/api")
    c = httpx.Client(base_url="/nowhere")
    c.get("/orders")  # no_py_twice


async def awaited():
    async with httpx.AsyncClient(base_url="http://orders/api") as c:
        await c.get("/orders")  # py_async
    async with aiohttp.ClientSession(base_url="http://orders") as s:
        await s.get("/api/orders")  # py_aiohttp
    async with aiohttp.ClientSession(base_url="http://orders/api/") as t:
        await t.get("orders")  # no_py_aiohttp_base_path


class Holder:
    def __init__(self, given):
        self.session = requests.Session()
        self.client = httpx.Client(base_url="http://orders/api")
        self.given = given
        self.requests = requests.Session()
        self.moved = httpx.Client(base_url="/api")

    def load(self):
        self.session.get("/api/orders")  # py_field
        self.client.get("/orders")  # py_field_httpx
        self.given.get("/api/orders")  # no_py_field
        self.requests.post("/api/orders")  # py_named_as_the_scan_reads

    def move(self):
        self.moved = httpx.Client(base_url="/nowhere")
        self.moved.get("/orders")  # no_py_field_moved
''',
    "client/shared.py": "store = {}\n",
}

#: What each call of the tree reaches, by the name in its comment.
LINKED = {
    "scan": "get_order", "base": "get_order", "type_argument": "list_orders",
    "next_line": "create_order", "constant_url": "list_orders", "sum": "get_order",
    "query": "list_orders", "tail": "list_orders", "host": "create_order",
    "no_base": "delete_order", "base_constant": "list_orders", "base_imported": "list_orders",
    "base_unknown": "list_orders", "base_unknown_slash": "list_orders",
    "spread_last": "list_orders", "spread_first": "list_orders",
    "options_unread": "list_orders", "base_sum": "get_order", "empty_url": "list_orders",
    "defaults_changed": "list_orders", "absolute_ignores_base": "root_orders",
    "default_import": "list_orders", "instance_called": "create_order", "barrel": "list_orders",
    "renamed": "list_orders", "anonymous_default": "list_orders",
    "instance_request": "create_order", "library_renamed": "list_orders",
    "declared_type": "list_orders", "config": "create_order",
    "config_default_method": "list_orders", "config_url_first": "create_order",
    "config_request": "create_order",
    "same_file": "list_orders", "field": "list_orders", "field_assigned": "list_orders",
    "named_as_the_scan_reads": "list_orders", "made_alike": "list_orders",
    "made_alike_again": "create_order",
    "local": "list_orders", "commonjs": "list_orders",
    "angular": "get_order", "angular_type_argument": "create_order",
    "angular_next_line": "list_orders", "angular_inject": "list_orders",
    "angular_field_url": "list_orders", "angular_field_slot": "delete_order",
    "angular_parameter": "list_orders",
    "py_module": "create_order", "py_factory": "list_orders", "py_module_httpx": "list_orders",
    "py_sum": "get_order", "py_unknown_host": "list_orders", "py_request": "create_order",
    "py_request_keywords": "create_order", "py_keyword": "list_orders",
    "py_parameter": "list_orders", "py_parameter_httpx": "list_orders",
    "py_inline": "list_orders", "py_inline_httpx": "list_orders", "py_local": "delete_order",
    "py_with_base": "create_order", "py_absolute": "root_orders", "py_with": "list_orders",
    "py_base_unknown": "list_orders", "py_async": "list_orders", "py_aiohttp": "list_orders",
    "py_field": "list_orders", "py_field_httpx": "list_orders",
    "py_named_as_the_scan_reads": "create_order",
}


@pytest.fixture(scope="module")
def surveyed(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, Any]]:
    root = tmp_path_factory.mktemp("clients")
    files = {
        "api/main.py": _API, "requirements.txt": "fastapi\nhttpx\nrequests\n",
        "package.json": '{"name": "web", "dependencies": {"axios": "1", "@angular/core": "17"}}',
        **_WEB, **_PYTHON,
    }
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    out = root / "out.json"
    run_behavior_map(repo_root=root, out_path=out)
    return root, json.loads(out.read_text())


def _label(root: Path, node: dict[str, Any]) -> str:
    """The name in the comment that ends the call's line, or a later line of
    the same statement."""
    lines = (root / node["path"]).read_text().splitlines()[node["span"]["start_line"] - 1:]
    mark = "# " if node["path"].endswith(".py") else "// "
    return next(line.rpartition(mark)[2] for line in lines if mark in line)


def _http_edges(surveyed: tuple[Path, dict[str, Any]]) -> list[tuple[str, dict[str, Any], str]]:
    """(name of the call, edge, name of the handler) of every HTTP edge."""
    root, survey = surveyed
    nodes = {node["id"]: node for node in survey["nodes"]}
    return [
        (_label(root, nodes[edge["src"]]), edge, nodes[edge["dst"]]["name"])
        for edge in survey["edges"]
        if (edge.get("meta") or {}).get("detection_pattern") == "http_url"
        and nodes[edge["src"]]["kind"] == "call_site"
    ]


def test_every_form_reaches_its_handler_and_no_control_does(surveyed) -> None:
    found = sorted((label, handler) for label, _edge, handler in _http_edges(surveyed))
    assert found == sorted(LINKED.items())


def test_the_edge_has_the_shape_of_the_library_call(surveyed) -> None:
    """The same facts as ``axios.get``'s edge, and the confidence its rules give."""
    edges = {label: edge for label, edge, _handler in _http_edges(surveyed)}
    scan, base = edges["scan"], edges["base"]
    assert {**scan["meta"], "url_path": ""} == {**base["meta"], "url_path": ""}
    assert (scan["type"], scan["confidence"]) == (base["type"], base["confidence"]) == ("calls", 0.8)
    assert base["meta"]["url_path"] == "/api/orders/{id}"
    assert edges["base_unknown"]["meta"]["url_type"] == "literal"
    assert edges["constant_url"]["meta"]["url_type"] == "constant"
    assert (edges["tail"]["meta"]["url_type"], edges["tail"]["confidence"]) == ("variable", 0.65)
    assert edges["py_local"]["confidence"] == 0.9


def test_the_call_site_is_a_client_node_whether_or_not_it_is_linked(surveyed) -> None:
    root, survey = surveyed
    sites = {
        _label(root, node): node["meta"] for node in survey["nodes"]
        if (node.get("meta") or {}).get("call_kind") == "http"
    }
    assert sites["host"]["raw_url"] == "http://localhost:8000/api/orders"
    assert sites["request_base"]["url_path"] == "/nowhere/orders/{id}"
    for unread in ("no_url", "no_url_start", "no_literal_part", "no_py_url"):
        assert (sites[unread]["url_type"], sites[unread]["url_path"]) == ("unresolved", None)
    for no_client in ("no_cache", "no_shadowed", "no_py_store", "no_py_in_process"):
        assert no_client not in sites


def test_a_caller_or_a_file_that_cannot_be_read_gives_no_request(tmp_path: Path) -> None:
    (tmp_path / "old.py").write_text("print 'two'\n")
    caller = Symbol(
        id="python:old.py:1-1:f:function", name="f", kind="function", language="python",
        path="old.py", span=Span(1, 1, 0, 0), stable_id=f"{STABLE_ID_PREFIX}f")
    stubs = [
        Edge.create(src=src, dst="python:requests.Session:0-0:get:unresolved", edge_type="calls",
                    line=1, origin="python",
                    origin_run_id="run", is_resolved=False, meta={"callee_token": [1, 0]})
        for src in (caller.id, "python:gone.py:1-1:g:function")
    ]
    reader = ClientInstances(LinkerContext(repo_root=tmp_path, symbols=[caller], edges=stubs))
    assert reader.requests_in(tmp_path / "old.py", "") == {}
    assert reader.requests_in(tmp_path / "gone.py", "") == {}
