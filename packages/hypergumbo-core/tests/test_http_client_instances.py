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
import re
import time
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.identity_schemes import STABLE_ID_PREFIX
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers import _http_client_instances
from hypergumbo_core.linkers._http_client_instances import ClientInstances, _alternatives, _JsFile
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
@app.get("/v2/orders")
def second_orders(): return []
'''

_WEB = {
    "web/api.ts": '''\
import axios, { AxiosInstance } from 'axios';
import { BASE, moving, FALLBACK } from './config';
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
const HOST = 'http://orders';
export const orElse = axios.create({ baseURL: import.meta.env.VITE_API || '/api' });
export const nullish = axios.create({ baseURL: window.urls[0] ?? 'http://localhost/v2' });
export const oneOf = axios.create({ baseURL: moving ? 'http://localhost/api' : '/api' });
export const noneOf = axios.create({ baseURL: moving ? HERE + moving : `${moving}/x` });
export const eitherBase = axios.create({ baseURL: moving ? '/api' : '/v2' });
export const threeWays = axios.create({ baseURL: moving || moving ? '/v2' : '/v2' });
const DEFAULT = import.meta.env.VITE_API || '/api';
export const byDefault = axios.create({ baseURL: DEFAULT });
export const byFallback = axios.create({ baseURL: FALLBACK });
const options = { timeout: 5, baseURL: '/v2' };
export const byOptions = axios.create(options);
const changed = { baseURL: '/nowhere' };
changed.baseURL = '/api';
export const byChanged = axios.create(changed);
const bag = { baseURL: '/nowhere' };
export const byBag = axios.create(bag);
export function fill(bag) { return bag; }
export const quoted = axios.create({ "baseURL": '/v2' });
export const computed = axios.create({ baseURL: '/nowhere', [moving]: 1 });
const baseURL = '/v2';
export const shorthand = axios.create({ baseURL });
export const setLater = axios.create();
setLater.defaults.baseURL = '/v2';
export const setTwice = axios.create({ baseURL: '/api' });
setTwice.defaults.baseURL = '/v2';
export const setToEither = axios.create();
setToEither.defaults.baseURL = moving ? '/api' : '/v2';
export const setOverLines = axios.create();
setOverLines.defaults.baseURL = `/v2${
  moving}`;
''',
    "web/config.ts": "export const BASE = '/api';\nexport let moving = window.base;\n"
                     "export const FALLBACK: string = window.fallback\n  ?? '/v2';\n",
    "web/cache.ts": "export class Cache { get(k: string) { return k; } post(k: string, v: object) {} }\n",
    "web/named_api.ts": '''\
import Axios from 'axios';
import type { User } from '../types/api';
const lazy = () => import('./api');
export const api = Axios.create({
  baseURL: import.meta.env.VITE_API_URL || '/api',
});
''',
    "web/axios.ts": "import Axios from 'axios';\nconst axios = Axios.create({ baseURL: '/v2' });\nexport default axios;\n",
    "web/of_own_axios.ts": '''\
import axios from './axios';
import { api } from './named_api';
import { real, api as shown } from './exported';
const more = axios.create({ baseURL: '/api' });
export function f() {
  axios.get('/orders'); // own_axios
  api.get('/orders'); // named_as_a_path
  more.get('/orders'); // no_made_by_an_instance
  real.get('/orders'); // exported_as
  shown.get('/orders'); // no_other_exported_as
}
''',
    "web/shadowed_axios.ts": '''\
import axios from './axios';
import { Cache } from './cache';
export function f(axios: Cache) { axios.post('/api/orders', {}); } // scan_shadowed
''',
    "web/exported.ts": '''\
import axios from 'axios';
import { Cache } from './cache';
const api = axios.create({ baseURL: '/api' });
const kept = new Cache();
export { kept as api, api as real, };
''',
    "web/awaited.ts": '''\
import axios from 'axios';
import { api, orElse, nullish, oneOf, noneOf, eitherBase, threeWays } from './api';
import { byDefault, byFallback, byOptions, byChanged, byBag, quoted, computed, shorthand, setLater, setTwice, setToEither, setOverLines } from './api';
import request from './request';
import anonymous from './anonymous';
import moved from './anonymous';
moved.defaults.baseURL = '/v2';
export async function load(id: string, q: string, given) {
  await api.get<Order[]>('/orders'); // awaited
  const { data } = await axios.get<Order>(`/api/orders/${id}`); // awaited_library
  await axios<Order>({ url: '/api/orders' }); // awaited_config
  await request<Order>({ url: '/orders', method: 'post' }); // awaited_instance
  if (!api.get<boolean>('/orders')) return; // negated
  await Promise.all([api.get('/orders'), api.get(`/orders/${id}`)]); // two_on_a_line
  api.get('/orders'); [api].map((api) => api.get('/orders/1')); // rebound_on_the_line
  await anonymous<Order>({ url: '/orders' }); // anonymous_called
  moved.get('/orders'); // no_base_set_by_the_importer
  orElse.get('/orders'); // or_default
  nullish.get('/orders'); // nullish_default
  oneOf.get('/orders'); // same_path_either_way
  noneOf.get('/api/orders'); // no_arm_read
  eitherBase.get('/orders'); // no_base_of_two
  threeWays.get('/api/orders'); // choice_not_read
  byDefault.get('/orders'); // default_in_a_constant
  byFallback.get('/orders'); // default_in_an_imported_constant
  byOptions.get('/orders'); // options_constant
  byChanged.get('/api/orders'); // options_changed
  byBag.get('/api/orders'); // options_bound_twice
  quoted.get('/orders'); // quoted_key
  given().api({ url: '/orders' }); // no_member_of_that_name
  computed.get('/api/orders'); // computed_last
  shorthand.get('/orders'); // shorthand
  setLater.get('/orders'); // defaults_only
  setTwice.get('/orders'); // no_base_set_again
  setToEither.get('/orders'); // no_base_set_to_two
  setOverLines.get('/api/orders'); // base_over_lines
  api.get(); // no_argument
  api.get(-1); // no_url_number
  api.get('/orders', { baseURL: '/v2' }); // own_base
  api.get('/orders', { ...given, params: { q } }); // own_options
  api.post('/orders', { baseURL: '/nowhere' }, { baseURL: '/api' }); // own_base_after_a_body
  api.get(`/orders${q ? `?q=${q}` : ''}`); // nested_template
  api.get('//orders'); // no_protocol_relative
  const é = 'é😀'; api.get('/orders'); // after_wide_text
  api.get('/orders' as const); // no_url_cast
  api.get(`/orders/${id}` - 1); // no_url_operator
  return await api.post<Order>('/orders', {}); // awaited_returned
}
''',
    "web/shadows.ts": '''\
import http from './anonymous';
import other from './anonymous';
import axios, { AxiosInstance } from 'axios';
import { Cache } from './cache';
const nested = axios.create({ baseURL: '/api' });
const own: Wrapped = axios.create({ baseURL: '/api' });
let late: AxiosInstance;
let later: AxiosInstance;
function init() {
  late = axios.create({ baseURL: '/api' });
  later = axios.create({ baseURL: '/api' }); later = axios.create({ baseURL: '/v2' });
}
export function made() { const { http } = context(); return http.get('/orders'); } // no_default_shadowed
export function passed(cb = (x) => x, nested) { nested.get('/orders'); } // no_parameter_after_brackets
export function held(all: Cache[]) {
  own.get('/orders'); // declared_as_its_own
  if (ready() && other) { ready(); }
  other.get('/orders'); // default_not_shadowed
  late.get('/orders'); // assigned_once
  later.get('/orders'); // no_assigned_twice
}
export function given(end = ')', own: Cache) { own.get('/orders'); } // no_declared_parameter
''',
    "web/classes.ts": '''\
import axios, { AxiosInstance } from 'axios';
import { Cache } from './cache';
export class First {
  private api = axios.create({ baseURL: '/api' });
  #hidden = axios.create({ baseURL: '/v2' });
  load() {
    this.api.get('/orders'); // first_class
    this.#hidden.get('/orders'); // hidden_field
  }
}
export class Second {
  constructor(private api: Cache) {}
  load() { this.api.get('/orders'); } // no_second_class
}
export class Third {
  private readonly api: AxiosInstance;
  constructor() { this.api = axios.create({ baseURL: '/v2' }); }
  load() { this.api.get('/orders'); } // third_class
}
export class Fourth {
  private api: AxiosInstance;
  constructor(cache) { this.api = axios.create({ baseURL: '/api' }); }
  reset(cache) { this.api = cache; }
  load() { this.api.get('/orders'); } // no_field_given_another
}
function Old() { this.api = axios.create({ baseURL: '/v2' }); }
Old.prototype.load = function () { this.api.get('/orders'); }; // of_a_function
''',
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
  constructor(other) { this.made = axios.create({ baseURL: '/api' }); this.other = other; this.two = axios.create(); this.two = other; this.second = axios.create({ baseURL: '/v2' }); }
  load() {
    inner.get('/orders'); // same_file
    _axios.get('/orders'); // named_as_the_scan_reads
    chained.get('/orders'); // no_chained
    this.field.get('/orders'); // field
    this.made.get('/orders'); // field_assigned
    this.other.get('/api/orders'); // no_field
    this.two.get('/api/orders'); // no_field_twice
    this.second.get('/orders'); // two_made_on_a_line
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
    if (this.path == id) return;
    this.http.get(this.path); // angular_field_url
    this.http.get('/api/orders', { baseURL: '/nowhere' }); // angular_knows_no_base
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
import { inject } from '@angular/core';
export class Other {
  private readonly injected = inject(HttpClient);
  constructor(private http: HttpClient) {}
  load() {
    this.http.get('/api/orders'); // no_own_httpclient
    this.injected.get('/api/orders'); // no_own_injected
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
    "client/bindings.py": '''\
import aiohttp
import httpx
from httpx import MockTransport

switched = httpx.Client(base_url="http://orders/api")
if __debug__:
    switched = dict()
declared: httpx.Client
declared = httpx.Client(base_url="http://orders/api")
replaced = httpx.Client(base_url="http://orders/api")
moved = httpx.Client(base_url="http://orders/api")
moved.base_url = "http://orders/v2"
answers = MockTransport(print)


def f():
    global replaced
    switched.get("/orders")  # no_py_rebound_by_an_if
    declared.get("/orders")  # py_declared_first
    replaced = {}


def g():
    replaced.get("/orders")  # no_py_global
    moved.get("/orders")  # no_py_rebased
    mocked = httpx.Client(transport=httpx.MockTransport(print), base_url="http://orders/api")
    mocked.get("/orders")  # no_py_mocked
    named = httpx.Client(transport=answers, base_url="http://orders/api")
    named.get("/orders")  # no_py_mocked_by_name
    plain = httpx.Client(transport=httpx.HTTPTransport(), base_url="http://orders/api")
    plain.get("/orders"), plain.get("/orders/1")  # py_two_on_a_line


def h():
    c = httpx.Client(base_url="http://orders/api")
    c.get("/orders")  # py_rebased_elsewhere


def i():
    c = httpx.Client(base_url="http://orders/api")
    c.base_url = "http://orders/v2"
    c.get("/orders")  # no_py_rebased_here


async def positional():
    async with aiohttp.ClientSession("http://orders/api") as s:
        await s.get("orders")  # no_py_aiohttp_first_argument


class First:
    def __init__(self):
        self.c: httpx.Client = httpx.Client(base_url="http://orders/api")

    def load(self, other):
        other.c = httpx.Client(base_url="http://orders/v2")
        self.c.get("/orders")  # py_first_class


class Second:
    def __init__(self):
        self.c = httpx.Client(base_url="http://orders/v2")
        self.d = httpx.Client(base_url="http://orders/api")

    def load(self):
        self.c.get("/orders")  # py_second_class
        self.d.get("/orders")  # no_py_field_rebased
        self.d.base_url = "http://orders/v2"


class Third:
    def __init__(self, c):
        self.c = httpx.Client(base_url="http://orders/api")
        self.c = c

    def load(self):
        self.c.get("/orders")  # no_py_field_given_another
''',
    "client/app_beside.py": '''\
import httpx
from api.main import app
runs = httpx.Client(app=app)


def f(typed: httpx.Client):
    typed.get("/api/orders")  # no_py_typed_beside_an_app
''',
}

#: What each call of the tree reaches, by the name in its comment.
LINKED: dict[str, str | tuple[str, ...]] = {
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
    "angular_parameter": "list_orders", "angular_knows_no_base": "list_orders",
    "py_module": "create_order", "py_factory": "list_orders", "py_module_httpx": "list_orders",
    "py_sum": "get_order", "py_unknown_host": "list_orders", "py_request": "create_order",
    "py_request_keywords": "create_order", "py_keyword": "list_orders",
    "py_parameter": "list_orders", "py_parameter_httpx": "list_orders",
    "py_inline": "list_orders", "py_inline_httpx": "list_orders", "py_local": "delete_order",
    "py_with_base": "create_order", "py_absolute": "root_orders", "py_with": "list_orders",
    "py_base_unknown": "list_orders", "py_async": "list_orders", "py_aiohttp": "list_orders",
    "py_field": "list_orders", "py_field_httpx": "list_orders",
    "py_named_as_the_scan_reads": "create_order",
    "own_axios": "second_orders", "named_as_a_path": "list_orders", "exported_as": "list_orders",
    "scan_shadowed": "create_order",
    "awaited": "list_orders", "awaited_library": "get_order", "awaited_config": "list_orders",
    "awaited_instance": "create_order", "negated": "list_orders",
    "awaited_returned": "create_order", "two_on_a_line": ("get_order", "list_orders"),
    "rebound_on_the_line": "list_orders", "anonymous_called": "list_orders",
    "or_default": "list_orders", "nullish_default": "second_orders",
    "same_path_either_way": "list_orders", "no_arm_read": "list_orders",
    "choice_not_read": "list_orders",
    "default_in_a_constant": "list_orders", "default_in_an_imported_constant": "second_orders",
    "options_constant": "second_orders", "options_changed": "list_orders", "options_bound_twice": "list_orders",
    "quoted_key": "second_orders", "computed_last": "list_orders", "shorthand": "second_orders",
    "defaults_only": "second_orders", "base_over_lines": "list_orders", "own_base": "second_orders", "own_options": "list_orders",
    "own_base_after_a_body": "create_order", "nested_template": "list_orders",
    "after_wide_text": "list_orders",
    "declared_as_its_own": "list_orders",
    "two_made_on_a_line": "second_orders", "of_a_function": "second_orders", "default_not_shadowed": "list_orders", "assigned_once": "list_orders",
    "first_class": "list_orders", "hidden_field": "second_orders", "third_class": "second_orders",
    "py_declared_first": "list_orders", "py_two_on_a_line": ("get_order", "list_orders"),
    "py_rebased_elsewhere": "list_orders", "py_first_class": "list_orders",
    "py_second_class": "second_orders",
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
    assert found == sorted(
        (label, handler) for label, reached in LINKED.items()
        for handler in ([reached] if isinstance(reached, str) else reached))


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


def test_text_with_no_end_gives_nothing() -> None:
    assert _alternatives("a || (b") == []
    assert _alternatives("a ? 'x' : 'y'") == [" 'x' ", " 'y'"]
    assert _JsFile("a.js", "f(a, (b", []).arguments(2) == []


def test_a_minified_file_is_not_read_whole_for_each_call() -> None:
    """A file of one line: a call's surroundings are a stretch of it."""
    file = _JsFile("a.js", "x" * 9_000, [])
    assert file.line_around(5_000) == (3_000, 7_000)
    assert file.line_around(10) == (0, 2_010)


def test_the_whole_file_is_not_searched_for_each_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """300 calls ask for a type, a field, an import or nothing at all: what
    they ask of the file as a whole is searched for once and looked up after."""
    lines = [
        "import { HttpClient } from '@angular/common/http'; class A { base = '/api';",
        *(f"m{n}(k) {{ this.http.get(`${{this.base}}/{n}`); bare{n}(k); k.get({n}); }}"
          for n in range(100)),
        "}"]
    caller = Symbol(
        id="javascript:a.js:1-1:file:file", name="a.js", kind="file", language="javascript",
        path="a.js", span=Span(1, 1, 0, 0), stable_id=f"{STABLE_ID_PREFIX}f")
    stubs = [
        Edge.create(
            src=caller.id, dst=f"javascript:external:0-0:{name}:unresolved", edge_type="calls",
            line=line, origin="javascript", origin_run_id="run", is_resolved=False,
            meta={"callee_token": [line, written.index(called)], **facts})
        for line, written in enumerate(lines[1:-1], 2)
        for name, called, facts in (
            ("get", "get", {"receiver_type_hint": "HttpClient"}),
            (f"bare{line - 2}", "bare", {}), ("get", f"get({line - 2})", {}))
    ]
    searches: list[str] = []

    class Counted:
        """``re``, its searches of a text counted."""

        def __getattr__(self, name: str) -> Any:
            if name in ("search", "finditer", "findall", "subn"):
                searches.append(name)
            return getattr(re, name)

    reader = ClientInstances(LinkerContext(repo_root=tmp_path, symbols=[caller], edges=stubs))
    monkeypatch.setattr(_http_client_instances, "re", Counted())
    found = reader.requests_in(tmp_path / "a.js", "\n".join(lines))
    assert [call.url for call in found.values()] == [f"/api/{n}" for n in range(100)]
    assert 0 < len(searches) < 20


def test_a_bundle_is_read_in_time_that_grows_with_its_size() -> None:
    """A bundle is one pair of parentheses around all of its code. Read with the square
    of its size, 200 kB took half a minute and a real one (900 kB, mitmproxy) did not end."""
    code = "a=b;" * 50_000
    bundle = f"(function(){{{code}}})();let use=(cb=(x)=>x, api)=>api;//" + " " * 200_000
    started = time.monotonic()
    assert _JsFile("bundle.js", bundle, [])._nested_parameters >= {"cb", "x", "api"}
    assert time.monotonic() - started < 5
