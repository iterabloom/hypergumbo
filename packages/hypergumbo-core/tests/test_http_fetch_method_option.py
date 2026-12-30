# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/http.py
"""A ``fetch`` call's HTTP method is read from its options, whatever form
its URL takes.

``fetch(`/api/plumbuses/${id}/schleem`, {method: 'POST'})`` was linked to
the GET handler of that path: a URL written as a template literal, or held
in a variable, was given ``GET`` without its options being read, and only a
quoted URL followed by a flat options object was read at all.

The method is ``GET`` when the call gives no options, or options that name
no method and spread nothing in; the method the options state as a string
literal; and NOT READ for everything else (options passed as a variable, a
``method`` that is no literal, a spread that may carry one). A call whose
method was not read is marked ``ANY`` and linked only when one route has its
path: no verb is asserted for it.

Each reading test has a control beside it.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.identity_schemes import STABLE_ID_PREFIX
from hypergumbo_core.ir import Span, Symbol
from hypergumbo_core.linkers.http import (
    METHOD_NOT_READ,
    _fetch_method,
    _scan_javascript_file,
    link_http,
)


def _scan(code: str) -> list[tuple[str, str, str]]:
    return [(c.method, c.url, c.url_type) for c in _scan_javascript_file(Path("api.ts"), code)]


def _route(method: str, path: str = "/api/plumbuses/{id}/schleem") -> Symbol:
    name = f"{method.lower()}_schleem"
    return Symbol(
        id=f"python:app.py:1-2:{name}:function", name=name, kind="function", path="app.py",
        span=Span(start_line=1, start_col=0, end_line=2, end_col=0), language="python",
        stable_id=f"{STABLE_ID_PREFIX}{name}",
        meta={"concepts": [{"concept": "route", "path": path, "method": method}]},
    )


def _linked(tmp_path: Path, code: str, routes: list[Symbol]) -> list[tuple[str, str, float]]:
    """(route name, the method the edge states, confidence) of each edge."""
    (tmp_path / "client.ts").write_text(code)
    by_id = {r.id: r.name for r in routes}
    return [(by_id[e.dst], e.meta["http_method"], e.confidence)
            for e in link_http(tmp_path, routes).edges]


# ── the filed case ───────────────────────────────────────────────

TEMPLATED_POST = "fetch(`/api/plumbuses/${id}/schleem`, {\n    method: 'POST'\n})\n"


def test_a_templated_post_is_linked_to_the_post_handler_and_not_to_the_get(
        tmp_path: Path) -> None:
    routes = [_route("GET"), _route("POST")]
    assert _linked(tmp_path, TEMPLATED_POST, routes) == [("post_schleem", "POST", 0.8)]


def test_a_templated_get_is_still_linked_to_the_get_handler(tmp_path: Path) -> None:
    """Control: the same URL with no options."""
    routes = [_route("GET"), _route("POST")]
    code = "fetch(`/api/plumbuses/${id}/schleem`)\n"
    assert _linked(tmp_path, code, routes) == [("get_schleem", "GET", 0.8)]


def test_a_templated_post_with_no_post_handler_is_linked_to_nothing(tmp_path: Path) -> None:
    """Control: the GET handler of the path is not the POST's target."""
    assert _linked(tmp_path, TEMPLATED_POST, [_route("GET")]) == []


# ── the scan, by the form of the URL ─────────────────────────────────

@pytest.mark.parametrize(("code", "found"), [
    ("fetch(`/api/items/${id}`, {method: 'DELETE'})", ("DELETE", "/api/items/{id}", "literal")),
    ("fetch(`/api/items`, { method: \"put\", body })", ("PUT", "/api/items", "literal")),
    ("fetch(`/api/items`, {headers: {a: 1, b: 2}, method: 'PATCH'})",
     ("PATCH", "/api/items", "literal")),
    ("fetch(`/api/items`, {cache: 'no-store'})", ("GET", "/api/items", "literal")),
    ("fetch(`/api/items`)", ("GET", "/api/items", "literal")),
])
def test_a_template_url_takes_the_method_its_options_state(
        code: str, found: tuple[str, str, str]) -> None:
    assert _scan(code) == [found]


@pytest.mark.parametrize(("code", "method"), [
    ("const u = '/api/items';\nfetch(u, {method: 'POST'})", "POST"),
    ("const u = '/api/items';\nfetch(u)", "GET"),
    ("const u = '/api/items';\nfetch(u, {credentials: 'include'})", "GET"),
])
def test_a_url_held_in_a_variable_takes_it_too(code: str, method: str) -> None:
    ((found, url, _kind),) = _scan(code)
    assert (found, url) == (method, "/api/items")


@pytest.mark.parametrize(("code", "method"), [
    ("fetch('/api/items', {method: 'POST'})", "POST"),
    ("fetch('/api/items', {method: 'post'})", "POST"),
    # An options object with a nested one before the method: the quoted-URL
    # form read ``GET`` for this, its pattern stopping at the first brace.
    ("fetch('/api/items', {body: JSON.stringify({a: 1}), method: 'POST'})", "POST"),
    ("fetch('/api/items', {headers: {'X-Method': 'DELETE'}})", "GET"),
    ("fetch('/api/items')", "GET"),
])
def test_a_quoted_url_takes_it_through_nested_braces(code: str, method: str) -> None:
    assert _scan(code) == [(method, "/api/items", "literal")]


# ── a method that is not read ────────────────────────────────────────

NOT_READ = [
    "fetch(`/api/items`, options)",
    "fetch(`/api/items`, makeOptions())",
    "fetch(`/api/items`, {method: verb})",
    "fetch(`/api/items`, {method})",
    "fetch(`/api/items`, {method: write ? 'POST' : 'PUT'})",
    "fetch(`/api/items`, {...defaults})",
    "fetch(`/api/items`, {method: 'POST', ...overrides})",
]


@pytest.mark.parametrize("code", NOT_READ)
def test_a_method_the_options_do_not_state_as_a_literal_is_not_read(code: str) -> None:
    assert _scan(code) == [(METHOD_NOT_READ, "/api/items", "literal")]


def test_the_last_writer_of_the_options_object_wins() -> None:
    """As in JavaScript: a literal after a spread is the method."""
    assert _scan("fetch(`/api/items`, {...defaults, method: 'POST'})") == [
        ("POST", "/api/items", "literal")]


def test_an_options_object_whose_end_is_not_found_is_not_read() -> None:
    assert _fetch_method("fetch(`/a`, {method: 'POST'", len("fetch(`/a`")) == METHOD_NOT_READ
    long = "fetch(`/a`, {body: '" + "x" * 5000 + "', method: 'POST'})"
    assert _fetch_method(long, len("fetch(`/a`")) == METHOD_NOT_READ


def test_a_url_that_is_an_expression_is_read_to_its_end() -> None:
    """``fetch(base + '/x')`` gives no options: ``GET``, as before. Measured
    on the repositories at hand, most calls whose URL is an expression are
    this one."""
    at = len("fetch(base")
    assert _fetch_method("fetch(base + '/x')", at) == "GET"
    assert _fetch_method("fetch(base + '/x', {method: 'POST'})", at) == "POST"
    assert _fetch_method("fetch(base + path(a, b) + 'x,y)', {method: 'PUT'})", at) == "PUT"
    assert _fetch_method("fetch(base + '/x', options)", at) == METHOD_NOT_READ
    assert _scan("fetch(base + '/items')") == [("GET", "base", "unresolved")]


def test_a_first_argument_whose_end_is_not_found_is_not_read() -> None:
    assert _fetch_method("fetch(base + '/x'", len("fetch(base")) == METHOD_NOT_READ
    assert _fetch_method("fetch(base]", len("fetch(base")) == METHOD_NOT_READ
    long = "fetch(base + '" + "x" * 5000 + "')"
    assert _fetch_method(long, len("fetch(base")) == METHOD_NOT_READ


def test_a_string_or_a_nested_object_does_not_split_the_options() -> None:
    text = "fetch(`/a`, {body: '{, method: \\'GET\\'', meta: [1, {method: 'PUT'}], method: 'POST'})"
    assert _fetch_method(text, len("fetch(`/a`")) == "POST"
    assert _fetch_method("fetch(`/a`, {methodology: 'x'})", len("fetch(`/a`")) == "GET"
    assert _fetch_method("fetch(`/a`,)", len("fetch(`/a`")) == "GET"


def test_a_call_whose_method_was_not_read_is_linked_only_when_one_route_has_its_path(
        tmp_path: Path) -> None:
    code = "fetch(`/api/plumbuses/${id}/schleem`, options)\n"
    # One route of the path: the call can be no other's. No verb is asserted.
    assert _linked(tmp_path, code, [_route("POST")]) == [("post_schleem", METHOD_NOT_READ, 0.65)]
    # Two: nothing says which.
    assert _linked(tmp_path, code, [_route("GET"), _route("POST")]) == []
    # None of that path.
    assert _linked(tmp_path, code, [_route("POST", "/api/other")]) == []
