# SPDX-License-Identifier: AGPL-3.0-or-later
"""Protocol linker: HTTP client-server for detecting cross-language API calls.

This linker detects HTTP client calls (fetch, axios, AngularJS $http, jQuery $.ajax,
OpenAPI clients, requests, httpx, Go net/http, RestClient, HTTParty, Faraday,
Net::HTTP, RestTemplate, Retrofit, and Elm ``Http`` / ``Utils.Api`` calls) and links
them to server route handlers detected by language analyzers.

Two URL shapes get special handling beyond the literal case. JS/TS template
literals are folded to a comparable path before matching, so
``fetch(`/api/users/${id}`)`` lines up with a server route carrying a path
parameter. A template literal that stops at an unresolved slot, or is not
anchored at ``/``, keeps its literal prefix as url_type="variable"; if that
prefix has 2 or more path segments it falls back to prefix matching against
known routes. A bare-identifier URL (``fetch(API_URL)``) goes through the
shared ``_name_args`` resolver (WI-luhod): bound to a same-file module-scope
string constant, it becomes that URL (url_type="constant") and is matched like
a literal; otherwise it is url_type="unresolved", recorded as a client symbol
with no ``url_path``, and never matched -- its text is not a path.

Detected Client Patterns
------------------------
JavaScript/TypeScript:
- fetch("/api/users") - Fetch API with literal URL
- fetch(API_URL) - Fetch API with variable URL
- fetch("/api/users", { method: "POST" }) - with options: the method is read
  from the options object whatever the URL's form (quoted, a variable, a
  template literal). A method the options do not state as a string literal
  is NOT READ, and the call is marked ``ANY`` (``_fetch_method``)
- authFetch("/api/users", { method: "POST" }) - a wrapper named xFetch, only
  with a quoted URL and options that state a method
- axios.get("/api/users") - Axios library with literal URL
- axios.get(config.apiUrl) - Axios with variable URL
- __request(OpenAPI, { method: 'GET', url: '/api/users' }) - OpenAPI generated clients
- $http.get("/api/users") - AngularJS $http service
- $http({method: 'GET', url: '/api/users'}) - AngularJS config object
- $.get("/api/users") - jQuery shorthand
- $.post("/api/users", data) - jQuery shorthand
- $.ajax({url: '/api/users', type: 'GET'}) - jQuery $.ajax
- axios.create({ baseURL: "/api" }).. api.get("/users"), axios({ method, url }),
  Angular's this.http.get<User[]>("/api/users") - calls on a client object
  (``_http_client_instances``)

Python:
- requests.get("/api/users") - requests library with literal URL
- requests.get(API_URL) - requests library with variable URL
- httpx.get("/api/users") - httpx library
- session.get("/api/users") on a requests.Session, httpx.Client, httpx.AsyncClient
  or aiohttp.ClientSession (``_http_client_instances``)

A client object is known by where it comes from, never by its name, and its
base URL is joined to the call's. That module says how, and what is not read:
interceptors, wrappers (``apiFetch(..)``), instances a factory function returns.

Go:
- http.Get("/api/users") - net/http standard library
- http.Post("/api/users", contentType, body) - net/http POST
- http.Head("/api/users") - net/http HEAD
- http.NewRequest("DELETE", "/api/users/1", nil) - explicit method
- http.NewRequestWithContext(ctx, "PATCH", "/api/users/1", body) - with context

Ruby:
- RestClient.get("/api/users") - rest-client gem
- HTTParty.get("/api/users") - httparty gem
- Faraday.get("/api/users") - faraday gem
- Net::HTTP.get(URI("/api/users")) - stdlib net/http
- Net::HTTP.post_form(URI("/api/users"), data) - stdlib net/http POST
- Net::HTTP.get_response(URI("/api/users")) - stdlib net/http

Java:
- restTemplate.getForObject("/api/users", ...) - Spring RestTemplate
- restTemplate.postForEntity("/api/users", ...) - Spring RestTemplate
- restTemplate.exchange("/api/users", HttpMethod.GET, ...) - Spring RestTemplate
  (``put`` and ``delete`` are deliberately NOT matched as bare RestTemplate
  methods — they collide with ``HashMap.put`` / ``List.delete``; use
  ``exchange()`` for RestTemplate PUT/DELETE)
- @GET("/api/users") - Retrofit annotation
- @POST("/api/items") - Retrofit annotation

Elm (``_scan_elm_file``):
- Utils.Api.get (apiUrl ++ "/path") - wrapper module; the base-URL variable
  is dropped as the host and the literal path is matched
- Http.get { url = "/path", ... } - elm/http method-named record forms
- Http.request { method = "POST", url = "/path", ... } - explicit-method
  record, with the method and url fields in either order
- let url = String.join "/" [ apiUrl, "silence", uuid ] in
  Utils.Api.get url ... - let-bound fold (``_find_elm_let_bound_url_calls``);
  identifier items become ``{name}`` placeholders

Identifier URL Detection
------------------------
- const API_URL = '/api/users'; fetch(API_URL) -> url '/api/users',
  url_type="constant", matched and scored as a literal (0.9; 0.8
  cross-language). Python, JS/TS, Java ``static final String`` and Go
  ``const`` resolve; Ruby has no resolver rules, so its identifiers stay
  unresolved.
- fetch(API_URL) with API_URL imported, a parameter or dotted
  (``config.apiUrl``) -> url_type="unresolved": a client symbol, no route edge.
  The identifier text is never route-matched.
- A template literal folded to a prefix -> url_type="variable", 0.65.

Server Route Matching
---------------------
Routes are matched by:
1. HTTP method (GET, POST, PUT, DELETE, etc.)
2. URL path pattern (exact match or parameterized)

A call whose method was not read is matched by its path alone, at 0.65, and
only when one endpoint has that path (``_only_endpoint_of``); the prefix
fallback for a truncated URL is not tried for it.

Parameterized routes are supported:
- /users/:id (Express/Rails style)
- /users/{id} (FastAPI/Retrofit style)
- /users/<id> (Flask style)
- /users/<int:id> (Flask, Django) and /users/{id:int} (Starlette): with a
  converter, whose name is not checked against the value, except that a
  ``path`` converter also takes slashes

How It Works
------------
1. Collect route symbols from language analyzers, identified by
   ``meta['framework_role']=='route'`` or ``concept: route`` — not by
   ``kind``, which is ``function`` for a route handler (ADR-0027)
2. Scan source files for HTTP client calls, and read the unresolved calls of
   the graph whose receiver is a client object
3. Extract URL and method from each call (literal or variable)
4. Match to route symbols by method + path pattern
5. Create canonical 'calls' edges with meta['protocol']='http' linking
   client to server (WI-vumum-juvil)

Why This Design
---------------
- Cross-language linking enables full-stack code understanding
- Regex-based client detection is fast and portable
- Route matching handles common parameterization patterns
- Symbols for client calls enable slice traversal from either end
- Identifier URLs are resolved by the same resolver the message-queue, IPC,
  event-sourcing and websocket linkers use, so a constant means the same
  thing in all five
"""

from __future__ import annotations

import functools
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Iterator
from urllib.parse import urlparse

from .. import resolved_by
from ..analyze.base import (
    make_site_stable_id,
    make_symbol_id,
    sanitize_id_name_segment,
)
from ..discovery import find_non_test_files
from ..ir import AnalysisRun, Edge, PASS_VERSION, Span, Symbol, make_pass_id
from ..pass_silence import silence_reason_for_candidates
from ..routes import is_route, method_matches, method_token, route_of
from ..taxonomy import JS_TS_LANGUAGES, extension_globs
from ..url_folding import (
    fold_array_join,
    fold_string_interpolation,
    load_url_folding_registry,
)
from .registry import LinkerContext, LinkerResult, LinkerRequirement, register_linker, always_on_unreviewed
from ._text_filters import js_ts_language_from_path, read_masked_source
from ._name_args import KIND_UNRESOLVED, ConstantResolver, name_arg_from_match

if TYPE_CHECKING:
    from ._http_client_instances import ClientInstances

PASS_ID = make_pass_id("http-linker")


@dataclass
class HttpClientCall:
    """Represents a detected HTTP client call."""

    method: str  # GET, POST, PUT, DELETE, etc.
    url: str  # The URL string from the call
    line: int  # Line number in source
    file_path: str  # Source file path
    language: str  # Source language
    # "literal" (a string at the site), "constant" (an identifier bound to a
    # same-file module-scope string, resolved), "unresolved" (any other bare
    # identifier: the URL is NOT known), or "variable" (a template literal
    # folded to a literal prefix).
    url_type: str = "literal"
    # The index of the method's name in the file's masked text, where a call
    # read by the library's name may also be read as one on an instance.
    verb_at: int = -1


@dataclass
class HttpLinkResult:
    """Result of HTTP client-server linking."""

    edges: list[Edge] = field(default_factory=list)
    symbols: list[Symbol] = field(default_factory=list)
    run: AnalysisRun | None = None


# Pattern for matching variable identifiers (e.g., API_URL, config.apiUrl)
_IDENTIFIER = r"[a-zA-Z_][a-zA-Z0-9_]*(?:\.[a-zA-Z_][a-zA-Z0-9_]*)*"

# Combined pattern: matches either quoted string literal or variable identifier
# Group 1: literal URL, Group 2: variable identifier
_URL_ARG = rf"(?:['\"]([^'\"]+)['\"]|({_IDENTIFIER}))"

# Python HTTP client patterns - supports both literal URLs and variables
PYTHON_REQUESTS_PATTERN = re.compile(
    rf"""(?:requests|httpx)\.
        (get|post|put|patch|delete|head|options)
        \s*\(\s*
        {_URL_ARG}""",
    re.VERBOSE | re.IGNORECASE,
)

# JavaScript fetch pattern - supports both literal URLs and variables. Its
# method is read from what follows the URL (``_fetch_method``).
JS_FETCH_PATTERN = re.compile(
    rf"""fetch\s*\(\s*{_URL_ARG}""",
    re.VERBOSE,
)

# A wrapper named for what it wraps: authFetch("/api/x", {method: "POST"}). The
# name alone says little (``onFetch(x)``), so it is a call only with a quoted
# URL and options that state a method.
JS_FETCH_WRAPPER_PATTERN = re.compile(r"""\w+Fetch\s*\(\s*(["'])((?:(?!\1)[^\\\n])+)\1""")

# JavaScript axios pattern - supports both literal URLs and variables
JS_AXIOS_PATTERN = re.compile(
    rf"""axios\.(get|post|put|patch|delete|head|options)
        \s*\(\s*{_URL_ARG}""",
    re.VERBOSE | re.IGNORECASE,
)

# OpenAPI-generated client pattern (__request from @hey-api/openapi-ts, etc.)
# Matches: __request(OpenAPI, { method: 'GET', url: '/api/v1/items/' })
JS_OPENAPI_REQUEST_PATTERN = re.compile(
    r"""__request\s*\(\s*\w+\s*,\s*\{[^}]*
        method\s*:\s*["'](\w+)["'][^}]*
        url\s*:\s*["']([^"']+)["']""",
    re.VERBOSE | re.IGNORECASE | re.DOTALL,
)

# Alternative OpenAPI pattern where url comes before method
JS_OPENAPI_REQUEST_ALT_PATTERN = re.compile(
    r"""__request\s*\(\s*\w+\s*,\s*\{[^}]*
        url\s*:\s*["']([^"']+)["'][^}]*
        method\s*:\s*["'](\w+)["']""",
    re.VERBOSE | re.IGNORECASE | re.DOTALL,
)

# AngularJS $http service patterns
# $http.get/post/put/patch/delete("url") - method shorthand
JS_ANGULARJS_HTTP_PATTERN = re.compile(
    rf"""\$http\.(get|post|put|patch|delete|head|options)
        \s*\(\s*{_URL_ARG}""",
    re.VERBOSE | re.IGNORECASE,
)

# $http({method: 'GET', url: '/api/users'}) - config object (method before url)
JS_ANGULARJS_HTTP_CONFIG_PATTERN = re.compile(
    r"""\$http\s*\(\s*\{[^}]*
        method\s*:\s*["'](\w+)["'][^}]*
        url\s*:\s*["']([^"']+)["']""",
    re.VERBOSE | re.IGNORECASE | re.DOTALL,
)

# $http({url: '/api/users', method: 'POST'}) - config object (url before method)
JS_ANGULARJS_HTTP_CONFIG_ALT_PATTERN = re.compile(
    r"""\$http\s*\(\s*\{[^}]*
        url\s*:\s*["']([^"']+)["'][^}]*
        method\s*:\s*["'](\w+)["']""",
    re.VERBOSE | re.IGNORECASE | re.DOTALL,
)

# jQuery $.ajax({url: '/api/users', type: 'GET'}) or method: 'GET'
JS_JQUERY_AJAX_PATTERN = re.compile(
    r"""\$\.ajax\s*\(\s*\{[^}]*
        url\s*:\s*["']([^"']+)["'][^}]*
        (?:type|method)\s*:\s*["'](\w+)["']""",
    re.VERBOSE | re.IGNORECASE | re.DOTALL,
)

# jQuery $.ajax with type/method before url
JS_JQUERY_AJAX_ALT_PATTERN = re.compile(
    r"""\$\.ajax\s*\(\s*\{[^}]*
        (?:type|method)\s*:\s*["'](\w+)["'][^}]*
        url\s*:\s*["']([^"']+)["']""",
    re.VERBOSE | re.IGNORECASE | re.DOTALL,
)

# jQuery $.get/$.post shorthand - $.get("url", ...) or $.post("url", ...)
JS_JQUERY_SHORTHAND_PATTERN = re.compile(
    rf"""\$\.(get|post)\s*\(\s*{_URL_ARG}""",
    re.VERBOSE | re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# JS/TS template-literal fetch/axios (WI-sijoh)
# ---------------------------------------------------------------------------
#
# TypeScript / modern JavaScript widely uses backtick template literals with
# ${...} interpolation to build request URLs:
#
#     const API_PATH = "api/v1";
#     fetch(`${pathPrefix}/${API_PATH}${path}${queryString}`);
#
# The regex below matches `fetch(`...`)` and `axios.METHOD(`...`)` where
# the single backtick-delimited string contains the whole URL template.
# Nested template literals (backticks inside `${...}`) are rare in real
# client code — we intentionally do NOT recurse, and a file containing
# one will either miss the outer template or capture a truncated URL;
# either outcome is safe (no false-positive routes).
#
# The captured template is folded by _fold_template_literal() against
# module-scope const assignments extracted by _extract_module_constants().

# fetch(`TEMPLATE`, ...). Its method is read from what follows (``_fetch_method``).
JS_FETCH_TEMPLATE_PATTERN = re.compile(
    r"""fetch\s*\(\s*`([^`]*)`""",
    re.VERBOSE,
)

# axios.METHOD(`TEMPLATE`, ...)
JS_AXIOS_TEMPLATE_PATTERN = re.compile(
    r"""axios\.(get|post|put|patch|delete|head|options)
        \s*\(\s*`([^`]*)`""",
    re.VERBOSE | re.IGNORECASE,
)

#: The method of a client call whose verb the scan could not read. ``ANY`` is
#: what a route that answers every verb is called; a call marked so is linked
#: only when one route has its path.
METHOD_NOT_READ = "ANY"

#: How far past a fetch call's URL its options object is looked for. A request
#: body written in the call (a GraphQL query) is part of that object.
_FETCH_OPTIONS_SPAN = 40_000

_METHOD_LITERAL = re.compile(
    r"""(?:method|'method'|"method")\s*:\s*(['"`])([A-Za-z]+)\1
        \s*(?:(?:as|satisfies)\s+[\w.$]+\s*)?\Z""",
    re.VERBOSE,
)
_METHOD_KEY = re.compile(r"""(?:method|'method'|"method")\s*(?::|\Z)""")

#: What the reading of a call stops at: a quote, a slash, a bracket, a comma.
_JS_LANDMARK = re.compile(r"""['"`/(){}\[\],]""")
_JS_CLOSER = {"(": ")", "[": "]", "{": "}"}
#: A slash after one of these begins a regex literal; after a name, a number
#: or a closing bracket it divides.
_BEFORE_A_REGEX = frozenset("(,=:[!&|?{};+")
#: A regex literal, from its first slash. A slash inside ``[...]`` ends nothing.
_JS_REGEX_LITERAL = re.compile(r"/(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\[\n])+/")


def _after_js_literal(text: str, at: int, end: int) -> int:
    """The index just past the string, template or regex literal that begins
    at ``at``; ``at + 1`` when the character there begins none (a slash that
    divides); ``-1`` when the literal does not end before ``end``. A
    template's ``${...}`` is code, stepped over as code is."""
    opener = text[at]
    if opener == "/":
        regex = None
        if text[max(0, at - 200):at].rstrip()[-1:] in _BEFORE_A_REGEX:
            regex = _JS_REGEX_LITERAL.match(text, at, end)
        return regex.end() if regex else at + 1
    index = at + 1
    while index < end:
        if text[index] == "\\":
            index += 2
        elif text[index] == opener:
            return index + 1
        elif opener == "`" and text.startswith("${", index):
            closed_at = _next_at_level(text, index + 2, end, commas=False)
            if closed_at < 0 or text[closed_at] != "}":
                return -1
            index = closed_at + 1
        else:
            index += 1
    return -1


def _next_at_level(text: str, start: int, end: int, *, commas: bool = True) -> int:
    """The index of the first comma, or of the first bracket closing what
    ``start`` stands inside, at ``start``'s own level; ``-1`` when neither is
    found before ``end`` or the brackets between do not pair. Literals and
    nested brackets are stepped over, so nothing inside one counts."""
    awaited: list[str] = []
    index = start
    while (landmark := _JS_LANDMARK.search(text, index, end)) is not None:
        index, char = landmark.start(), landmark.group()
        if char in _JS_CLOSER:
            awaited.append(_JS_CLOSER[char])
        elif char in ")]}":
            if not awaited:
                return index
            if awaited.pop() != char:
                return -1
        elif char == ",":
            if commas and not awaited:
                return index
        else:
            index = _after_js_literal(text, index, end)
            if index < 0:
                return -1
            continue
        index += 1
    return -1


def _top_level_properties(text: str, start: int, end: int) -> "list[str] | None":
    """The properties of the object literal whose ``{`` is at ``start``, each
    as written; ``None`` when its closing brace is not found."""
    found: list[str] = []
    begin = start + 1
    while True:
        stop = _next_at_level(text, begin, end)
        if stop < 0 or text[stop] not in ",}":
            return None
        found.append(text[begin:stop].strip())
        if text[stop] == "}":
            return [written for written in found if written]
        begin = stop + 1


def _fetch_method(text: str, after_url: int, *, unstated: str = "GET") -> str:
    """The HTTP method of a ``fetch`` call, read from what follows its URL.

    ``after_url`` is a point inside the first argument, past the URL the scan
    read; the argument may go on (``base + '/x'``) and its end is found first.

    ``unstated`` (``GET``, fetch's default) when the call gives nothing more,
    or an options object that names no method and spreads nothing in. The
    method an options object states as a string literal. ``METHOD_NOT_READ``
    for everything else: options passed as a variable or a call, a ``method``
    that is no literal, a spread (``...opts``) or a computed key that may be
    one, an argument or an object whose end is not found. Within one object
    the last writer wins, as in JavaScript: ``{method: 'POST', ...opts}`` is
    not read, ``{...opts, method: 'POST'}`` is ``POST``."""
    end = min(len(text), after_url + _FETCH_OPTIONS_SPAN)
    closed_at = _next_at_level(text, after_url, end)
    if closed_at < 0 or text[closed_at] not in ",)":
        return METHOD_NOT_READ
    if text[closed_at] == ")":
        return unstated
    options_at = closed_at + 1
    while options_at < end and text[options_at].isspace():
        options_at += 1
    if text.startswith(")", options_at):
        return unstated
    if not text.startswith("{", options_at):
        return METHOD_NOT_READ
    properties = _top_level_properties(text, options_at, end)
    return METHOD_NOT_READ if properties is None else _stated_method(properties, unstated)


def _stated_method(properties: list[str], unstated: str) -> str:
    """The method the properties of an options object state (``_fetch_method``)."""
    method = unstated
    for written in properties:
        literal = _METHOD_LITERAL.match(written)
        if literal is not None:
            method = literal.group(2).upper()
        elif written.startswith(("...", "[")) or _METHOD_KEY.match(written):
            method = METHOD_NOT_READ
    return method


# Module-scope const/let/var assigned to a plain string literal.
# Anchored at line start (MULTILINE) with no leading indentation, so
# function-scope bindings are excluded — only top-level module bindings
# are safe to substitute without tracking scope.
JS_MODULE_CONST_PATTERN = re.compile(
    r"""^(?:export\s+)?(?:const|let|var)\s+
        ([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*
        ["']([^"']+)["']\s*;?\s*$""",
    re.VERBOSE | re.MULTILINE,
)

# Per-language URL-folding config is sourced from the YAML registry under
# ``hypergumbo_core/url_folding/`` so a new language's placeholder syntax or
# separator can be added by editing YAML rather than Python (WI-mugog). The
# lookups are dict-indexed (not ``.get(...)``) — a missing
# language key is a registry / YAML bug we want to surface loud at import,
# not silently fall back to a default.
_URL_FOLDING_CONFIG_BY_LANGUAGE: dict[str, dict[str, str]] = {
    v.language: v.config_dict() for v in load_url_folding_registry()
}
_JS_PLACEHOLDER_PATTERN: str = (
    _URL_FOLDING_CONFIG_BY_LANGUAGE["javascript"]["placeholder_pattern"]
)
_ELM_ARRAY_JOIN_SEPARATOR: str = (
    _URL_FOLDING_CONFIG_BY_LANGUAGE["elm"]["separator"]
)


# ---------------------------------------------------------------------------
# Elm HTTP client patterns (WI-tinip)
# ---------------------------------------------------------------------------
#
# Elm's HTTP idioms vary by library, but the dominant pattern in the
# Alertmanager UI (and most Elm 0.19+ apps) is to thread an `apiUrl`
# parameter through a wrapper module (`Utils.Api`) that exposes
# `get`/`post`/`put`/`delete` functions. The URL is built with `++`
# string concatenation:
#
#     Utils.Api.get (apiUrl ++ "/receivers") decoder
#     Utils.Api.post (apiUrl ++ "/silences") body decoder
#
# We also catch the stdlib `Http.get { url = "...", ... }` form and
# its `Http.request { method = "POST", url = "...", ... }` cousin.
#
# Captured in group 1 is the literal path portion (including the
# leading slash). The concatenated `apiUrl` prefix is treated as a
# host/base, so the path that remains is what we match against the Go
# route table (e.g. `/api/v2/alerts`). url_type is always "literal"
# because the string after `++` is a literal.
#
# URLs bound in a `let` via `String.join "/"` over a list (e.g.
# `fetchAlerts` in Alerts/Api.elm) are not matched by these patterns; the
# let-bound fold below handles them.
ELM_UTILS_API_PATTERN = re.compile(
    r"""Utils\.Api\.(get|post|put|patch|delete|head|options)
        \s*\(\s*
        [a-zA-Z_][a-zA-Z0-9_]*     # base-url variable (apiUrl, baseUrl, etc.)
        \s*\+\+\s*
        "([^"]+)"                   # literal path segment
    """,
    re.VERBOSE,
)

# Http.get { url = "..." } / Http.post { url = "..." } — core-library form
# Captures method from the call name, URL from the record field.
ELM_HTTP_RECORD_PATTERN = re.compile(
    r"""Http\.(get|post|put|patch|delete|head|options)
        \s*\{\s*[^}]*?
        url\s*=\s*"([^"]+)"
    """,
    re.VERBOSE | re.DOTALL,
)

# Http.request { method = "GET", url = "...", ... } — explicit-method form
ELM_HTTP_REQUEST_METHOD_PATTERN = re.compile(
    r"""Http\.request
        \s*\{\s*[^}]*?
        method\s*=\s*"(\w+)"[^}]*?
        url\s*=\s*"([^"]+)"
    """,
    re.VERBOSE | re.DOTALL,
)

# Http.request { url = "...", method = "GET", ... } — url before method
ELM_HTTP_REQUEST_URL_FIRST_PATTERN = re.compile(
    r"""Http\.request
        \s*\{\s*[^}]*?
        url\s*=\s*"([^"]+)"[^}]*?
        method\s*=\s*"(\w+)"
    """,
    re.VERBOSE | re.DOTALL,
)


# ---------------------------------------------------------------------------
# Elm let-bound ``String.join`` URL idiom (WI-rosan)
# ---------------------------------------------------------------------------
#
# Alertmanager's ``Silences/Api.elm`` and ``Alerts/Api.elm`` construct URLs
# via a ``let`` binding over ``String.join "/" [ apiUrl, ... ]`` and then
# pass the bound identifier to ``Utils.Api.<method>``. Example::
#
#     getSilence apiUrl uuid =
#         let
#             url =
#                 String.join "/" [ apiUrl, "silence", uuid ]
#         in
#         Utils.Api.send (Utils.Api.get url decoder)
#
# These calls are invisible to the direct-call Elm patterns above because the
# URL is indirected through a variable. This two-pass fold captures them:
#
#   1. Match every ``let <name> = String.join "/" [ <parts> ]`` binding.
#   2. Scan forward (bounded window) for a ``Utils.Api.<method> <name>``
#      call that consumes the bound identifier. If found, fold the list
#      items into a URL path.
#
# Parts are classified as literal string fragments (``"silence"`` or
# ``"silence" ++ <expr>`` — literal portion wins, ``++`` tail is dropped as
# a query/suffix continuation) or identifier references (``uuid``,
# ``silence.id`` — rewritten to ``{name}`` placeholders so
# ``_match_route_pattern`` can match them against Go route parameters).
# The first list item is assumed to be the base-URL variable (``apiUrl``,
# ``baseUrl``) and is dropped as the host prefix.

ELM_LET_STRING_JOIN_PATTERN = re.compile(
    r"""let\s+
        (?P<name>[a-zA-Z_]\w*)
        \s*=\s*
        String\.join\s+"/"\s+
        \[\s*(?P<parts>[^\[\]]*?)\s*\]
    """,
    re.VERBOSE | re.DOTALL,
)

# Elm ``Utils.Api.<method> <name>`` or ``Utils.Api.<method> (<name> ...)``
# call consuming a let-bound identifier. The ``<name>`` is interpolated via
# ``re.escape`` at match time since it varies per binding.
_ELM_URL_CALL_TEMPLATE = (
    r"""Utils\.Api\.
        (?P<method>get|post|put|patch|delete|head|options)
        \s+\(?\s*
        {name}\b
    """
)

# Scan window (chars) for finding the consuming call after a let-binding.
# Elm functions are typically short; 800 chars covers the largest realistic
# ``let ... in <body>`` block in the Alertmanager UI corpus.
_ELM_LET_CALL_WINDOW = 800


def _extract_url_from_match(
    match: re.Match,
    literal_group: int = 1,
    var_group: int = 2,
    resolver: ConstantResolver | None = None,
) -> tuple[str, str]:
    """Extract URL and url_type from a regex match.

    The _URL_ARG pattern captures:
    - Group literal_group: string literal (e.g., '/api/users')
    - Group var_group: identifier (e.g., API_URL, config.apiUrl)

    An identifier is resolved by the shared ``_name_args`` resolver
    (same-file module-scope string constant -> ``constant``, its value as the
    URL); anything else is ``unresolved`` and keeps the identifier text, which
    ``link_http`` never route-matches (WI-luhod).

    Returns:
        Tuple of (url, url_type): ``literal``, ``constant`` or ``unresolved``.
    """
    arg = name_arg_from_match(match, literal_group, var_group, resolver)
    return arg.label, arg.kind


def _extract_module_constants(content: str) -> dict[str, str]:
    """Extract module-scope string consts from a JS/TS source file (WI-sijoh).

    Scans for top-level ``const NAME = "value"`` (and ``let``/``var``/``export``
    variants) where the RHS is a single-line string literal. Function-scope
    bindings are excluded by the MULTILINE + line-start anchor in
    ``JS_MODULE_CONST_PATTERN``: any indentation means the binding lives
    inside a block, and folding it at call sites would be unsound.

    Numeric, object, array, and function-call RHS values are ignored — only
    plain string literals can be safely folded into URL templates.

    Deliberately separate from ``_name_args.ConstantResolver``, which resolves
    bare-identifier URLs: template folding needs a name -> value map for every
    slot at once, and this extractor's rule (any top-level single-line string
    binding) is the measured one. The resolver also rejects names rebound
    anywhere in the file, so using it here would change template matching
    without a measurement behind the change (WI-sijoh, WI-luhod).
    """
    return {
        m.group(1): m.group(2)
        for m in JS_MODULE_CONST_PATTERN.finditer(content)
    }


def _fold_template_literal(
    template: str, consts: dict[str, str]
) -> tuple[str, str]:
    """Fold ``${NAME}`` slots in a JS/TS template literal (WI-sijoh / WI-mugog).

    Thin JS/TS-specific wrapper around the generalised
    ``fold_string_interpolation`` engine from the ``url_folding`` package.
    The placeholder regex is read from ``url_folding/string_interpolation.yaml``
    so future tweaks to JS/TS slot syntax happen in YAML, not in Python.

    Returns ``(folded_url, url_type)`` per the engine contract — see
    ``hypergumbo_core.url_folding.fold_string_interpolation`` for the full
    folding strategy (host-prefix strip, path-segment param retention,
    template-continuation truncation).
    """
    return fold_string_interpolation(template, consts, _JS_PLACEHOLDER_PATTERN)


def _is_prefix_candidate(call_path: str) -> bool:
    """Return True when ``call_path`` is deep enough for prefix route matching.

    Used by the variable-URL fallback in ``link_http`` (WI-sijoh). A prefix
    of ``/`` or ``/api`` could match nearly every route in a medium-sized
    API and would drown real signal in noise — require at least two non-
    empty path segments (e.g. ``/api/v1``) before allowing prefix fallback.
    """
    segments = [seg for seg in call_path.split("/") if seg]
    return len(segments) >= 2


def _extract_path_from_url(url: str) -> str | None:
    """Extract the path component from a URL.

    Args:
        url: A URL string, either full (http://...) or path-only (/api/...)

    Returns:
        The path component, or None if invalid.
    """
    if not url:
        return None

    # Strip query parameters
    url = url.split("?")[0]

    # If it's a full URL, parse it
    if url.startswith(("http://", "https://")):
        parsed = urlparse(url)
        return parsed.path or "/"

    # Otherwise it's already a path
    return url


#: A parameter of a route path, with its converter when it states one:
#: ``<name>`` and ``<conv:name>``, ``{name}`` and ``{name:conv}``, ``:name``.
_ROUTE_PARAMETER = re.compile(
    r"<(?:(?P<before>\w+):)?\w+>|\{\w+(?::(?P<after>[^{}]*))?\}|:\w+")


#: What the converters that Flask, Django and Starlette share by name take.
_CONVERTER_TAKES = {
    "path": ".+",
    "int": r"\d+",
    "float": r"\d+(?:\.\d+)?",
    "uuid": r"[0-9a-fA-F]{8}-?(?:[0-9a-fA-F]{4}-?){3}[0-9a-fA-F]{12}",
}

#: A segment holding a part that was not read (``{}``, ``${id}``, ``%s``,
#: ``:id``): it may be any value.
_UNREAD_SEGMENT = r"[^/]*[{%:][^/]*"


def _parameter_regex(parameter: re.Match[str]) -> str:
    """What a route parameter takes: one segment, unless its converter says
    more or less (``_CONVERTER_TAKES``)."""
    converter = parameter["before"] or parameter["after"]
    takes = _CONVERTER_TAKES.get(converter)
    return f"(?:{takes}|{_UNREAD_SEGMENT})" if takes else "[^/]+"


@functools.lru_cache(maxsize=None)
def _route_regex(route_pattern: str) -> re.Pattern[str]:
    """The route as an expression: its dots are literal, a parameter is not.

    Kept for the process: a tree's routes are each held against every request
    of the tree, and there can be more of them than ``re`` keeps compiled."""
    return re.compile(_ROUTE_PARAMETER.sub(_parameter_regex, route_pattern.replace(".", r"\.")))


def _match_route_pattern(request_path: str, route_pattern: str) -> bool:
    """Check if a request path matches a route pattern.

    Handles parameterized routes (``_ROUTE_PARAMETER``).

    Args:
        request_path: The actual path from the HTTP call (e.g., /users/123)
        route_pattern: The route pattern (e.g., /users/:id)

    Returns:
        True if the path matches the pattern.
    """
    # Normalize trailing slashes
    request_path = request_path.rstrip("/") or "/"
    route_pattern = route_pattern.rstrip("/") or "/"

    # Exact match
    if request_path == route_pattern:
        return True

    try:
        return _route_regex(route_pattern).fullmatch(request_path) is not None
    except re.error:  # pragma: no cover
        return False


# Go HTTP client patterns
# http.Get/Post/Head("url") - supports both literal URLs and variables
GO_HTTP_SIMPLE_PATTERN = re.compile(
    rf"""http\.(Get|Post|Head)\s*\(\s*{_URL_ARG}""",
    re.VERBOSE,
)

# http.NewRequest("METHOD", "url", body) - explicit method
GO_HTTP_NEW_REQUEST_PATTERN = re.compile(
    rf"""http\.NewRequest\s*\(\s*["'](\w+)["']\s*,\s*{_URL_ARG}""",
    re.VERBOSE,
)

# http.NewRequestWithContext(ctx, "METHOD", "url", body) - with context
GO_HTTP_NEW_REQUEST_CTX_PATTERN = re.compile(
    rf"""http\.NewRequestWithContext\s*\(\s*\w+\s*,\s*["'](\w+)["']\s*,\s*{_URL_ARG}""",
    re.VERBOSE,
)


# Ruby HTTP client patterns
# RestClient.get/post/put/patch/delete("url") - rest-client gem
# HTTParty.get/post/put/patch/delete("url") - httparty gem
# Faraday.get/post/put/patch/delete("url") - faraday gem
RUBY_HTTP_LIB_PATTERN = re.compile(
    rf"""(?:RestClient|HTTParty|Faraday)\.
        (get|post|put|patch|delete|head|options)
        \s*\(\s*
        {_URL_ARG}""",
    re.VERBOSE | re.IGNORECASE,
)

# Net::HTTP.get/get_response(URI("url")) or Net::HTTP.get(URI.parse("url"))
# Net::HTTP.post_form(URI("url"), data)
RUBY_NET_HTTP_PATTERN = re.compile(
    r"""Net::HTTP\.(get|post_form|get_response)
        \s*\(\s*
        URI(?:\.parse)?\s*\(\s*
        ["']([^"']+)["']""",
    re.VERBOSE,
)

# Java RestTemplate patterns
# restTemplate.getForObject/getForEntity/postForObject/postForEntity/patchForObject("url", ...)
# Note: `put` and `delete` are excluded because they're too common as generic
# method names (HashMap.put, List.delete, etc.), causing false positives.
# Use the exchange() pattern (below) for RestTemplate PUT/DELETE detection.
JAVA_REST_TEMPLATE_PATTERN = re.compile(
    rf"""\w+\.(getForObject|getForEntity|postForObject|postForEntity|
        patchForObject)
        \s*\(\s*
        {_URL_ARG}""",
    re.VERBOSE,
)

# restTemplate.exchange("url", HttpMethod.METHOD, ...)
JAVA_REST_TEMPLATE_EXCHANGE_PATTERN = re.compile(
    rf"""\w+\.exchange\s*\(\s*
        {_URL_ARG}\s*,\s*
        HttpMethod\.(\w+)""",
    re.VERBOSE,
)

# Retrofit annotations: @GET("/api/users"), @POST("/api/users"), etc.
JAVA_RETROFIT_ANNOTATION_PATTERN = re.compile(
    r"""@(GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS)
        \s*\(\s*
        ["']([^"']+)["']""",
    re.VERBOSE,
)


def _find_source_files(root: Path) -> Iterator[Path]:
    """Find files that might contain HTTP client calls.

    Skips minified files (``*.min.js``, ``*.min.ts``) which can produce
    false-positive HTTP call detections from compressed library code.
    """
    # JS/TS extensions come from the shared list (WI-hizon); every suffix not
    # dispatched to another scanner below reaches the JS/TS one.
    patterns = [
        "**/*.py", *extension_globs(*JS_TS_LANGUAGES),
        "**/*.go", "**/*.rb", "**/*.java", "**/*.elm",
    ]
    for path in find_non_test_files(root, patterns):
        if path.stem.endswith(".min"):
            continue
        yield path


def _scan_python_file(file_path: Path, content: str) -> list[HttpClientCall]:
    """Scan a Python file for HTTP client calls."""
    calls: list[HttpClientCall] = []
    resolver = ConstantResolver(content, "python")  # WI-luhod

    for match in PYTHON_REQUESTS_PATTERN.finditer(content):
        method = match.group(1).upper()
        # Groups: 1=method, 2=literal URL, 3=variable URL
        url, url_type = _extract_url_from_match(match, literal_group=2, var_group=3, resolver=resolver)
        line_num = content[: match.start()].count("\n") + 1

        calls.append(
            HttpClientCall(
                method=method,
                url=url,
                line=line_num,
                file_path=str(file_path),
                language="python",
                url_type=url_type,
                verb_at=match.start(1),
            )
        )

    return calls


def _scan_javascript_file(file_path: Path, content: str) -> list[HttpClientCall]:
    """Scan a JavaScript/TypeScript file for HTTP client calls."""
    calls: list[HttpClientCall] = []
    resolver = ConstantResolver(content, js_ts_language_from_path(file_path))  # WI-luhod

    # Module-scope string consts used for template-literal folding (WI-sijoh).
    # Extracted once per file; reused for every fetch/axios template below.
    module_consts = _extract_module_constants(content)

    # Template-literal fetch/axios calls (WI-sijoh). Processed alongside
    # the quoted-URL patterns below; no de-dup is needed because the
    # JS_FETCH_PATTERN / JS_AXIOS_PATTERN _URL_ARG alternation only
    # matches ['"]...['"] or a bare identifier — never a backtick
    # template, so the two scan passes are disjoint.
    for match in JS_FETCH_TEMPLATE_PATTERN.finditer(content):
        template = match.group(1)
        url, url_type = _fold_template_literal(template, module_consts)
        line_num = content[: match.start()].count("\n") + 1
        calls.append(
            HttpClientCall(
                method=_fetch_method(content, match.end()),
                url=url,
                line=line_num,
                file_path=str(file_path),
                language=js_ts_language_from_path(file_path),
                url_type=url_type,
            )
        )

    for match in JS_AXIOS_TEMPLATE_PATTERN.finditer(content):
        method = match.group(1).upper()
        template = match.group(2)
        url, url_type = _fold_template_literal(template, module_consts)
        line_num = content[: match.start()].count("\n") + 1
        calls.append(
            HttpClientCall(
                method=method,
                url=url,
                line=line_num,
                file_path=str(file_path),
                language=js_ts_language_from_path(file_path),
                url_type=url_type,
                verb_at=match.start(1),
            )
        )

    for match in JS_FETCH_WRAPPER_PATTERN.finditer(content):
        method = _fetch_method(content, match.end(), unstated="")
        if method in ("", METHOD_NOT_READ):
            continue
        calls.append(
            HttpClientCall(
                method=method,
                url=match.group(2),
                line=content[: match.start()].count("\n") + 1,
                file_path=str(file_path),
                language=js_ts_language_from_path(file_path),
                url_type="literal",
            )
        )

    # fetch with a quoted URL or a variable. The method is read from what
    # follows the URL argument, whatever the URL's form.
    for match in JS_FETCH_PATTERN.finditer(content):
        # Groups: 1=literal URL, 2=variable URL
        url, url_type = _extract_url_from_match(match, literal_group=1, var_group=2, resolver=resolver)
        line_num = content[: match.start()].count("\n") + 1

        calls.append(
            HttpClientCall(
                method=_fetch_method(content, match.end()),
                url=url,
                line=line_num,
                file_path=str(file_path),
                language=js_ts_language_from_path(file_path),
                url_type=url_type,
            )
        )

    # Check for axios calls - supports variables
    for match in JS_AXIOS_PATTERN.finditer(content):
        method = match.group(1).upper()
        # Groups: 1=method, 2=literal URL, 3=variable URL
        url, url_type = _extract_url_from_match(match, literal_group=2, var_group=3, resolver=resolver)
        line_num = content[: match.start()].count("\n") + 1

        calls.append(
            HttpClientCall(
                method=method,
                url=url,
                line=line_num,
                file_path=str(file_path),
                language=js_ts_language_from_path(file_path),
                url_type=url_type,
                verb_at=match.start(1),
            )
        )

    # Check for OpenAPI-generated __request() calls (literal URLs only)
    openapi_matches = set()
    for match in JS_OPENAPI_REQUEST_PATTERN.finditer(content):
        method = match.group(1).upper()
        url = match.group(2)
        line_num = content[: match.start()].count("\n") + 1

        calls.append(
            HttpClientCall(
                method=method,
                url=url,
                line=line_num,
                file_path=str(file_path),
                language=js_ts_language_from_path(file_path),
                url_type="literal",
            )
        )
        openapi_matches.add(match.start())

    # Check alternative pattern (url before method)
    for match in JS_OPENAPI_REQUEST_ALT_PATTERN.finditer(content):
        if match.start() in openapi_matches:  # pragma: no cover
            continue  # Already captured
        url = match.group(1)
        method = match.group(2).upper()
        line_num = content[: match.start()].count("\n") + 1

        calls.append(
            HttpClientCall(
                method=method,
                url=url,
                line=line_num,
                file_path=str(file_path),
                language=js_ts_language_from_path(file_path),
                url_type="literal",
            )
        )

    # Check for AngularJS $http.method() calls - supports variables
    for match in JS_ANGULARJS_HTTP_PATTERN.finditer(content):
        method = match.group(1).upper()
        # Groups: 1=method, 2=literal URL, 3=variable URL
        url, url_type = _extract_url_from_match(match, literal_group=2, var_group=3, resolver=resolver)
        line_num = content[: match.start()].count("\n") + 1

        calls.append(
            HttpClientCall(
                method=method,
                url=url,
                line=line_num,
                file_path=str(file_path),
                language=js_ts_language_from_path(file_path),
                url_type=url_type,
            )
        )

    # Check for AngularJS $http({method: ..., url: ...}) config object
    angularjs_config_matches = set()
    for match in JS_ANGULARJS_HTTP_CONFIG_PATTERN.finditer(content):
        method = match.group(1).upper()
        url = match.group(2)
        line_num = content[: match.start()].count("\n") + 1

        calls.append(
            HttpClientCall(
                method=method,
                url=url,
                line=line_num,
                file_path=str(file_path),
                language=js_ts_language_from_path(file_path),
                url_type="literal",
            )
        )
        angularjs_config_matches.add(match.start())

    # Check alternative pattern (url before method)
    for match in JS_ANGULARJS_HTTP_CONFIG_ALT_PATTERN.finditer(content):
        if match.start() in angularjs_config_matches:  # pragma: no cover
            continue
        url = match.group(1)
        method = match.group(2).upper()
        line_num = content[: match.start()].count("\n") + 1

        calls.append(
            HttpClientCall(
                method=method,
                url=url,
                line=line_num,
                file_path=str(file_path),
                language=js_ts_language_from_path(file_path),
                url_type="literal",
            )
        )

    # Check for jQuery $.get/$.post shorthand
    for match in JS_JQUERY_SHORTHAND_PATTERN.finditer(content):
        method = match.group(1).upper()
        # Groups: 1=method, 2=literal URL, 3=variable URL
        url, url_type = _extract_url_from_match(match, literal_group=2, var_group=3, resolver=resolver)
        line_num = content[: match.start()].count("\n") + 1

        calls.append(
            HttpClientCall(
                method=method,
                url=url,
                line=line_num,
                file_path=str(file_path),
                language=js_ts_language_from_path(file_path),
                url_type=url_type,
            )
        )

    # Check for jQuery $.ajax({url: ..., type/method: ...})
    jquery_ajax_matches = set()
    for match in JS_JQUERY_AJAX_PATTERN.finditer(content):
        url = match.group(1)
        method = match.group(2).upper()
        line_num = content[: match.start()].count("\n") + 1

        calls.append(
            HttpClientCall(
                method=method,
                url=url,
                line=line_num,
                file_path=str(file_path),
                language=js_ts_language_from_path(file_path),
                url_type="literal",
            )
        )
        jquery_ajax_matches.add(match.start())

    # Check alternative pattern (type/method before url)
    for match in JS_JQUERY_AJAX_ALT_PATTERN.finditer(content):
        if match.start() in jquery_ajax_matches:  # pragma: no cover
            continue
        method = match.group(1).upper()
        url = match.group(2)
        line_num = content[: match.start()].count("\n") + 1

        calls.append(
            HttpClientCall(
                method=method,
                url=url,
                line=line_num,
                file_path=str(file_path),
                language=js_ts_language_from_path(file_path),
                url_type="literal",
            )
        )

    return calls


def _scan_go_file(file_path: Path, content: str) -> list[HttpClientCall]:
    """Scan a Go file for HTTP client calls.

    Detects standard library net/http patterns:
    - http.Get/Post/Head("url") — simple shorthand calls
    - http.NewRequest("METHOD", "url", body) — explicit method
    - http.NewRequestWithContext(ctx, "METHOD", "url", body) — with context
    """
    calls: list[HttpClientCall] = []
    resolver = ConstantResolver(content, "go")  # WI-luhod

    # http.Get/Post/Head("url")
    for match in GO_HTTP_SIMPLE_PATTERN.finditer(content):
        method = match.group(1).upper()
        # Groups: 1=method name, 2=literal URL, 3=variable URL
        url, url_type = _extract_url_from_match(match, literal_group=2, var_group=3, resolver=resolver)
        line_num = content[: match.start()].count("\n") + 1

        calls.append(
            HttpClientCall(
                method=method,
                url=url,
                line=line_num,
                file_path=str(file_path),
                language="go",
                url_type=url_type,
            )
        )

    # http.NewRequest("METHOD", "url", body)
    for match in GO_HTTP_NEW_REQUEST_PATTERN.finditer(content):
        method = match.group(1).upper()
        # Groups: 1=method, 2=literal URL, 3=variable URL
        url, url_type = _extract_url_from_match(match, literal_group=2, var_group=3, resolver=resolver)
        line_num = content[: match.start()].count("\n") + 1

        calls.append(
            HttpClientCall(
                method=method,
                url=url,
                line=line_num,
                file_path=str(file_path),
                language="go",
                url_type=url_type,
            )
        )

    # http.NewRequestWithContext(ctx, "METHOD", "url", body)
    for match in GO_HTTP_NEW_REQUEST_CTX_PATTERN.finditer(content):
        method = match.group(1).upper()
        # Groups: 1=method, 2=literal URL, 3=variable URL
        url, url_type = _extract_url_from_match(match, literal_group=2, var_group=3, resolver=resolver)
        line_num = content[: match.start()].count("\n") + 1

        calls.append(
            HttpClientCall(
                method=method,
                url=url,
                line=line_num,
                file_path=str(file_path),
                language="go",
                url_type=url_type,
            )
        )

    return calls


def _scan_ruby_file(file_path: Path, content: str) -> list[HttpClientCall]:
    """Scan a Ruby file for HTTP client calls.

    Detects three families of Ruby HTTP clients:
    - RestClient, HTTParty, Faraday: LIB.method("url") pattern
    - Net::HTTP: Net::HTTP.get/post_form/get_response(URI("url")) pattern
    """
    calls: list[HttpClientCall] = []
    resolver = ConstantResolver(content, "ruby")  # WI-luhod

    # RestClient/HTTParty/Faraday.method("url")
    for match in RUBY_HTTP_LIB_PATTERN.finditer(content):
        method = match.group(1).upper()
        # Groups: 1=method, 2=literal URL, 3=variable URL
        url, url_type = _extract_url_from_match(match, literal_group=2, var_group=3, resolver=resolver)
        line_num = content[: match.start()].count("\n") + 1

        calls.append(
            HttpClientCall(
                method=method,
                url=url,
                line=line_num,
                file_path=str(file_path),
                language="ruby",
                url_type=url_type,
            )
        )

    # Net::HTTP.get/post_form/get_response(URI("url"))
    for match in RUBY_NET_HTTP_PATTERN.finditer(content):
        method_name = match.group(1).lower()
        url = match.group(2)
        line_num = content[: match.start()].count("\n") + 1

        # Map method names to HTTP methods
        if method_name == "post_form":
            http_method = "POST"
        else:
            # get and get_response both map to GET
            http_method = "GET"

        calls.append(
            HttpClientCall(
                method=http_method,
                url=url,
                line=line_num,
                file_path=str(file_path),
                language="ruby",
                url_type="literal",
            )
        )

    return calls


# Map RestTemplate method names to HTTP methods
_REST_TEMPLATE_METHOD_MAP = {
    "getforobject": "GET",
    "getforentity": "GET",
    "postforobject": "POST",
    "postforentity": "POST",
    "patchforobject": "PATCH",
}


def _scan_java_file(file_path: Path, content: str) -> list[HttpClientCall]:
    """Scan a Java file for HTTP client calls.

    Detects two families of Java HTTP clients:
    - Spring RestTemplate: restTemplate.getForObject/getForEntity/postForObject/
      postForEntity/patchForObject, plus exchange() (put/delete excluded — see
      JAVA_REST_TEMPLATE_PATTERN)
    - Retrofit: @GET/@POST/@PUT/@DELETE/@PATCH annotations
    """
    calls: list[HttpClientCall] = []
    resolver = ConstantResolver(content, "java")  # WI-luhod

    # RestTemplate method calls (getForObject, postForEntity, delete, put, etc.)
    for match in JAVA_REST_TEMPLATE_PATTERN.finditer(content):
        method_name = match.group(1).lower()
        # Groups: 1=method name, 2=literal URL, 3=variable URL
        url, url_type = _extract_url_from_match(match, literal_group=2, var_group=3, resolver=resolver)
        line_num = content[: match.start()].count("\n") + 1

        http_method = _REST_TEMPLATE_METHOD_MAP.get(method_name, "GET")

        calls.append(
            HttpClientCall(
                method=http_method,
                url=url,
                line=line_num,
                file_path=str(file_path),
                language="java",
                url_type=url_type,
            )
        )

    # RestTemplate.exchange("url", HttpMethod.METHOD, ...)
    for match in JAVA_REST_TEMPLATE_EXCHANGE_PATTERN.finditer(content):
        # Groups: 1=literal URL, 2=variable URL, 3=HTTP method
        url, url_type = _extract_url_from_match(match, literal_group=1, var_group=2, resolver=resolver)
        http_method = match.group(3).upper()
        line_num = content[: match.start()].count("\n") + 1

        calls.append(
            HttpClientCall(
                method=http_method,
                url=url,
                line=line_num,
                file_path=str(file_path),
                language="java",
                url_type=url_type,
            )
        )

    # Retrofit annotations: @GET("/api/users"), @POST("/api/items")
    for match in JAVA_RETROFIT_ANNOTATION_PATTERN.finditer(content):
        http_method = match.group(1).upper()
        url = match.group(2)
        line_num = content[: match.start()].count("\n") + 1

        calls.append(
            HttpClientCall(
                method=http_method,
                url=url,
                line=line_num,
                file_path=str(file_path),
                language="java",
                url_type="literal",
            )
        )

    return calls


def _parse_string_join_parts(parts: str) -> list[tuple[str, bool]]:
    """Parse the top-level comma-separated items inside ``String.join "/" [...]``.

    Returns a list of ``(value, is_literal)`` tuples. Items beginning with a
    ``"..."`` string literal are classified as literal (literal text is the
    value; any trailing ``++ <expr>`` is dropped). Anything else is classified
    as an identifier reference — the value is the last dotted component of
    the identifier (``silence.id`` → ``id``), which becomes a ``{name}``
    placeholder downstream. Unparseable items (empty or exotic) are skipped.
    """
    items: list[tuple[str, bool]] = []
    for raw in parts.split(","):
        segment = raw.strip()
        if not segment:
            continue
        literal_match = re.match(r'^"([^"]*)"', segment)
        if literal_match is not None:
            items.append((literal_match.group(1), True))
            continue
        ident_match = re.match(r"^[a-zA-Z_]\w*(?:\.\w+)*", segment)
        if ident_match is not None:
            last_component = ident_match.group(0).rsplit(".", 1)[-1]
            items.append((last_component, False))
            continue
    return items


def _fold_elm_string_join(parts: str) -> str | None:
    """Fold a ``String.join "/" [...]`` parts list into a URL path
    (WI-rosan / WI-mugog).

    Thin Elm-specific wrapper around the generalised ``fold_array_join``
    engine from the ``url_folding`` package. The ``"/"`` separator is read
    from ``url_folding/array_join.yaml`` so a future Clojure / Lisp variant
    can declare its own separator without touching this function.

    Returns the URL (``"/silence/{uuid}"``, ``"/alerts"``) or ``None`` when
    the list has fewer than two items (no path segments after the base URL).
    """
    items = _parse_string_join_parts(parts)
    return fold_array_join(items, _ELM_ARRAY_JOIN_SEPARATOR)


def _find_elm_let_bound_url_calls(
    content: str,
) -> list[tuple[str, str, int]]:
    """Find Elm ``Utils.Api.<method>`` calls whose URL comes from a
    ``let ... = String.join "/" [...]`` binding (WI-rosan).

    Returns a list of ``(method, url, line)`` tuples for each consumed
    let-binding. A let-binding whose identifier is never referenced by a
    subsequent ``Utils.Api.<method>`` call within the scan window is
    ignored — we don't invent calls that aren't in the source.
    """
    results: list[tuple[str, str, int]] = []
    for let_match in ELM_LET_STRING_JOIN_PATTERN.finditer(content):
        name = let_match.group("name")
        parts = let_match.group("parts")
        url = _fold_elm_string_join(parts)
        if url is None:
            continue
        window_end = let_match.end() + _ELM_LET_CALL_WINDOW
        tail = content[let_match.end():window_end]
        call_pattern = re.compile(
            _ELM_URL_CALL_TEMPLATE.format(name=re.escape(name)),
            re.VERBOSE,
        )
        call_match = call_pattern.search(tail)
        if call_match is None:
            continue
        method = call_match.group("method").upper()
        abs_pos = let_match.end() + call_match.start()
        line = content[:abs_pos].count("\n") + 1
        results.append((method, url, line))
    return results


def _scan_elm_file(file_path: Path, content: str) -> list[HttpClientCall]:
    """Scan an Elm file for HTTP client calls.

    Detects four idioms (WI-tinip):

    1. ``Utils.Api.get (apiUrl ++ "/path") ...`` — the Alertmanager-style
       wrapper-module pattern where a base-URL parameter is concatenated
       with a literal path.
    2. ``Http.get { url = "...", expect = ... }`` and the other
       method-named record forms from the ``elm/http`` core library.
    3. ``Http.request { method = "POST", url = "...", ... }`` and its
       reverse-order variant, for cases where the HTTP method is
       spelled out as a string field.
    4. ``let <name> = String.join "/" [ apiUrl, "path", ... ] in
       Utils.Api.<method> <name>`` — the indirect let-bound form used
       throughout Alertmanager's ``Silences/Api.elm`` and
       ``Alerts/Api.elm`` (WI-rosan). Identifier references in the
       list become ``{name}`` placeholders so the cross-language
       route matcher can bind them to Go route parameters.
    """
    calls: list[HttpClientCall] = []

    for match in ELM_UTILS_API_PATTERN.finditer(content):
        method = match.group(1).upper()
        url = match.group(2)
        line_num = content[: match.start()].count("\n") + 1
        calls.append(
            HttpClientCall(
                method=method,
                url=url,
                line=line_num,
                file_path=str(file_path),
                language="elm",
                url_type="literal",
            )
        )

    for match in ELM_HTTP_RECORD_PATTERN.finditer(content):
        method = match.group(1).upper()
        url = match.group(2)
        line_num = content[: match.start()].count("\n") + 1
        calls.append(
            HttpClientCall(
                method=method,
                url=url,
                line=line_num,
                file_path=str(file_path),
                language="elm",
                url_type="literal",
            )
        )

    for match in ELM_HTTP_REQUEST_METHOD_PATTERN.finditer(content):
        method = match.group(1).upper()
        url = match.group(2)
        line_num = content[: match.start()].count("\n") + 1
        calls.append(
            HttpClientCall(
                method=method,
                url=url,
                line=line_num,
                file_path=str(file_path),
                language="elm",
                url_type="literal",
            )
        )

    for match in ELM_HTTP_REQUEST_URL_FIRST_PATTERN.finditer(content):
        url = match.group(1)
        method = match.group(2).upper()
        line_num = content[: match.start()].count("\n") + 1
        calls.append(
            HttpClientCall(
                method=method,
                url=url,
                line=line_num,
                file_path=str(file_path),
                language="elm",
                url_type="literal",
            )
        )

    for method, url, line_num in _find_elm_let_bound_url_calls(content):
        calls.append(
            HttpClientCall(
                method=method,
                url=url,
                line=line_num,
                file_path=str(file_path),
                language="elm",
                url_type="literal",
            )
        )

    return calls


def _create_client_symbol(call: HttpClientCall, root: Path) -> Symbol:
    """Create a Symbol for an HTTP client call site.

    Emits ``kind="call_site"`` rather than ``kind="function"``: the
    producer names a **call site**, not a function definition, the same
    shape as ``abi_call`` / ``function_call`` / ``subprocess_call`` /
    ``db_query``, which share the ``call_site`` kind in
    ``AXIS_LANGUAGE_CONSTRUCT``. Two meta keys carry orthogonal
    information:

    * ``meta["call_kind"]="http"`` names the call-site specialisation
      (sibling of ``"db_query"`` / ``"subprocess"`` / ``"abi"``).
    * ``meta["framework_role"]="http_client"`` names the
      framework-participation role.

    Because the symbol is not a function, ``hypergumbo dead-code-maybe``
    does not flag a client fetch as a "dead function", and consumers
    enumerating callable kinds (``{"function", "method"}``) never see
    pseudo-function names like ``"GET event.request"``. (INV-mopif;
    audit-findings 0010 and 0013.)
    """
    rel_path = Path(call.file_path).relative_to(root) if root else Path(call.file_path)
    call_name = f"{call.method} {call.url}"

    return Symbol(
        id=make_symbol_id(call.language, str(rel_path), call.line, call.line, sanitize_id_name_segment(call_name), "call_site"),
        name=call_name,
        kind="call_site",
        path=call.file_path,
        span=Span(
            start_line=call.line,
            start_col=0,
            end_line=call.line,
            end_col=0,
        ),
        # ADR-0031 Class B: synthetic stand-in for an HTTP client call.
        language=None,
        discovery_language=call.language,
        protocol_origin="http",
        # The HTTP client call_site is a SITE-axis node: its identity folds the
        # declaring file's repo-relative path so two files issuing the same
        # request do not collide cross-file, which the file-blind LOGICAL
        # make_route_stable_id would cause. See ADR-0035 §3 (WI-napoh).
        stable_id=make_site_stable_id(
            "http", str(rel_path),
            f"{call.method}:{_extract_path_from_url(call.url) or call.url}",
        ),
        meta={
            "http_method": call.method,
            "url_path": (
                None if call.url_type == KIND_UNRESOLVED
                else _extract_path_from_url(call.url) or call.url
            ),
            "raw_url": call.url,
            "url_type": call.url_type,
            "framework_role": "http_client",
            "call_kind": "http",
        },
    )


def _names_the_handler(marker: Symbol, handler: Symbol) -> bool:
    """Whether a route marker is the registration of ``handler``: it was
    materialized from it, or its ``handler_ref`` is the handler's id or its
    name (``ctl.items`` names ``items``). A marker that records no handler
    (Go's, Django's) is the handler's when the handler serves its verb."""
    meta = marker.meta or {}
    if meta.get("materialized_from") == handler.id:
        return True
    ref = str(meta.get("handler_ref") or "")
    if ref:
        return ref == handler.id or ref.rsplit(".", 1)[-1] == handler.name.rsplit(".", 1)[-1]
    verb = str(meta.get("http_method") or "")
    return any(
        method_matches(concept.get("method"), verb)
        for concept in (handler.meta or {}).get("concepts", [])
        if isinstance(concept, dict) and concept.get("concept") == "route"
    )


def _only_endpoint_of(
    call_path: str, route_info: list[tuple[str, str, Symbol]], method: str | None = None,
) -> Symbol | None:
    """The one endpoint that answers ``call_path`` over HTTP, by ``method``
    when it is given and whatever its verb when it is not; ``None`` when there
    is none, or more than one.

    An endpoint is a handler together with the markers that name it: a survey
    gives both symbols for most routes, and one handler may serve several
    verbs. A marker whose handler is not in the tree stands for it. A route
    written as the path itself is preferred to one whose parameter happens to
    match (``/users/me`` beside ``/users/{id}``), as the frameworks prefer it."""
    wanted = call_path.rstrip("/") or "/"
    answering = [
        (route_path.rstrip("/") or "/", route)
        for route_path, route_method, route in route_info
        if (route_of(route) or {}).get("protocol") == "http"
        and (method is None or method_matches(route_method, method))
        and _match_route_pattern(call_path, route_path)
    ]
    exact = [route for route_path, route in answering if route_path == wanted]
    routes = exact or [route for _path, route in answering]
    markers = [r for r in routes if (r.meta or {}).get("framework_role") == "route"]
    handlers = {r.id: r for r in routes if (r.meta or {}).get("framework_role") != "route"}
    if method is not None and len(handlers) > 1 and markers:
        # A handler that states no verb is chosen by the marker that names it
        # for this one (Starlette's ``Route(path, view, methods=[..])``).
        handlers = {
            handler.id: handler for handler in handlers.values()
            if (route_of(handler) or {}).get("method")
            or any(_names_the_handler(marker, handler) for marker in markers)
        }
    unclaimed: dict[tuple[str, str], Symbol] = {}
    for marker in markers:
        if any(_names_the_handler(marker, handler) for handler in handlers.values()):
            continue
        ref = (marker.meta or {}).get("handler_ref")
        unclaimed.setdefault((marker.path, str(ref or marker.id)), marker)
    endpoints = [*handlers.values(), *unclaimed.values()]
    return endpoints[0] if len(endpoints) == 1 else None


def _route_table(route_symbols: list[Symbol]) -> list[tuple[str, str, Symbol]]:
    """``(path, method, symbol)`` of every route that states a path; the
    method is ``""`` when the route states none."""
    return [
        (path, method or "", route)
        for route in route_symbols
        for path, method in [_get_route_info_from_concept(route)] if path
    ]


def link_http(
    root: Path, route_symbols: list[Symbol], instances: "ClientInstances | None" = None,
) -> HttpLinkResult:
    """Link HTTP client calls to server route handlers.

    Args:
        root: Repository root path.
        route_symbols: Route-marker symbols from language analyzers.
        instances: The reader of calls on a client object. One it reads is
            not taken from the scan too (``_axios.get(..)``): only the reader
            knows the instance's base.

    Returns:
        HttpLinkResult with edges linking clients to servers.
    """
    start_time = time.time()
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

    edges: list[Edge] = []
    symbols: list[Symbol] = []
    files_scanned = 0

    # Collect all HTTP client calls
    all_calls: list[HttpClientCall] = []

    for file_path in _find_source_files(root):
        try:
            content = read_masked_source(file_path, encoding="utf-8", errors="ignore")
            files_scanned += 1

            if file_path.suffix == ".py":
                calls = _scan_python_file(file_path, content)
            elif file_path.suffix == ".go":
                calls = _scan_go_file(file_path, content)
            elif file_path.suffix == ".rb":
                calls = _scan_ruby_file(file_path, content)
            elif file_path.suffix == ".java":
                calls = _scan_java_file(file_path, content)
            elif file_path.suffix == ".elm":
                calls = _scan_elm_file(file_path, content)
            else:
                calls = _scan_javascript_file(file_path, content)

            held = instances.requests_in(file_path, content) if instances else {}
            all_calls.extend(call for call in calls if call.verb_at not in held)
            all_calls.extend(held.values())
        except (OSError, IOError):  # pragma: no cover
            pass

    # Pre-extract route metadata once to avoid per-call re-extraction.
    route_info = _route_table(route_symbols)

    # Group routes by HTTP method for faster filtering.
    # "ANY" or empty-method routes go into every method bucket.
    routes_by_method: dict[str, list[tuple[str, Symbol]]] = {}
    for route_path, route_method, route in route_info:
        method_key = route_method.upper() if route_method else ""
        if method_key and method_key != "ANY":
            routes_by_method.setdefault(method_key, []).append((route_path, route))
        else:
            # Wildcard route: add to a special "" bucket
            routes_by_method.setdefault("", []).append((route_path, route))

    # Create symbols for each client call
    for call in all_calls:
        client_symbol = _create_client_symbol(call, root)
        client_symbol.origin = [PASS_ID]
        client_symbol.origin_run_id = run.execution_id
        symbols.append(client_symbol)

        # An unresolved identifier's URL is not known, and its text is not a
        # path; matching it against routes would join ``fetch(API_URL)`` to a
        # route literally named ``API_URL`` (WI-luhod).
        if call.url_type == KIND_UNRESOLVED:
            continue

        # Try to match to a route symbol
        call_path = _extract_path_from_url(call.url)
        if not call_path:  # pragma: no cover
            continue

        # Check method-specific routes first, then wildcard routes
        call_method_upper = call.method.upper()
        verb_not_read = call_method_upper == METHOD_NOT_READ
        candidates = routes_by_method.get(call_method_upper, [])
        wildcard_candidates = routes_by_method.get("", [])

        matched_route: Symbol | None = None
        if verb_not_read:
            # No verb to choose by: the call is linked only when one endpoint
            # of the tree has its path. With two, nothing says which.
            matched_route = _only_endpoint_of(call_path, route_info)
            candidates = wildcard_candidates = []
        for route_path, route in candidates:
            if _match_route_pattern(call_path, route_path):
                matched_route = route
                break

        if matched_route is None:
            for route_path, route in wildcard_candidates:
                if _match_route_pattern(call_path, route_path):
                    matched_route = route
                    break

        # Prefix-match fallback for variable URLs (WI-sijoh). When a
        # template-literal fetch/axios call truncated at an unresolved
        # placeholder, the remaining literal prefix can still identify a
        # route family: any route whose path STARTS WITH the prefix is a
        # plausible target. First match wins — confidence is already
        # reduced to 0.65 for url_type='variable' below.
        #
        # Requires the prefix to contain at least one non-root `/` segment
        # (e.g., '/api/v1' qualifies; '/' or '/api' does not) so the
        # matching stays meaningful.
        if (
            matched_route is None
            and call.url_type == "variable"
            and _is_prefix_candidate(call_path)
        ):
            for route_path, route in candidates:
                if route_path.startswith(call_path):
                    matched_route = route
                    break
            if matched_route is None:
                for route_path, route in wildcard_candidates:
                    if route_path.startswith(call_path):
                        matched_route = route
                        break

        if matched_route is not None:
            # ADR-0031: read discovery_language for synthetic stand-ins
            # emitted by Class-B linker producers; fall back to language for
            # real-source declarations. The HTTP client symbol is Class B
            # (language=None, discovery_language=<host>), so this fallback
            # is what makes cross-language detection work.
            _client_lang = client_symbol.discovery_language or client_symbol.language
            _route_lang = matched_route.discovery_language or matched_route.language
            is_cross_language = _client_lang != _route_lang
            is_variable_url = call.url_type == "variable"

            # Lower confidence for variable URLs (can't verify at static analysis)
            # and for a call whose verb was not read.
            if is_variable_url or verb_not_read:
                base_confidence = 0.65
            elif is_cross_language:
                base_confidence = 0.8
            else:
                base_confidence = 0.9

            # HTTP is a wire protocol, not a relationship, so the edge is
            # canonical 'calls' + meta['protocol']='http' (ADR-0023 §6,
            # WI-vumum-juvil). URL string matching is a detection pattern,
            # not a framework, so it is recorded in meta["detection_pattern"]
            # rather than meta["framework_dispatch"] (ADR-0028;
            # audit-findings 0014).
            edge = Edge.create(
                src=client_symbol.id,
                dst=matched_route.id,
                edge_type="calls",
                line=call.line,
                confidence=base_confidence,
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                evidence_type="ast_call_direct",
                # derived-from endpoints: the client node is minted here; the route is joined by URL
                #   path (meta url_path)
                derived_from=[matched_route.id],
                resolved_by=resolved_by.KEY_MATCH,
            )
            # Not passed as ``meta=``: ``http_method`` is
            # registered on symbol_meta, a key has one axis (WI-kuhoh), and
            # the registration gate refuses it there.
            edge.meta = {
                **(edge.meta or {}),
                "protocol": "http",
                "http_method": call.method,
                "url_path": call_path,
                "url_type": call.url_type,
                "detection_pattern": "http_url",
            }
            edges.append(edge)

    # WI-lisan: the claim is what the scan found, never what was emitted.
    # A scan that read no file leaves the orchestrator's no_candidate_files.
    if files_scanned:
        run.silence_reason = silence_reason_for_candidates(all_calls)
    run.duration_ms = int((time.time() - start_time) * 1000)
    run.files_analyzed = files_scanned

    return HttpLinkResult(edges=edges, symbols=symbols, run=run)


# =============================================================================
# Linker Registry Integration
# =============================================================================


def _get_route_info_from_concept(symbol: Symbol) -> tuple[str | None, str | None]:
    """Extract ``(route_path, http_method)`` for HTTP client->route matching.

    Delegates to the canonical MARKER-FIRST ``routes.route_of``, so a marker
    that also carries a path-less ``concept == 'route'`` (Rails/Laravel/
    Phoenix/Sinatra dual-carry) still yields its path and stays in
    client->route matching (WI-tosul). The ``'WS'`` sentinel
    is reconstructed from ``route_of``'s normalized ``protocol`` so the method-key
    bucketing below (which treats WS like any non-ANY method) is preserved.
    """
    info = route_of(symbol)
    if info is None:
        return None, None
    method = method_token(info)
    return info["path"], method


def _get_route_symbols(ctx: LinkerContext) -> list[Symbol]:
    """Extract route symbols (marker OR ``concept == 'route'``) from context.

    Exactly ``routes.is_route``'s disjunction, via the canonical accessor
    (WI-tosul).
    """
    return [s for s in ctx.symbols if is_route(s)]


def _count_route_symbols(ctx: LinkerContext) -> int:
    """Count available route symbols for requirement check."""
    return len(_get_route_symbols(ctx))


HTTP_REQUIREMENTS = [
    LinkerRequirement(
        name="route_symbols",
        description="Route handler symbols (kind=route or route concept)",
        check=_count_route_symbols,
    ),
]


@register_linker(
    "http-linker",
    priority=60,  # Run after analyzers have produced route symbols
    description="HTTP client-server linking (fetch, axios, requests to routes)",
    requirements=HTTP_REQUIREMENTS,
    # CNF (WI-zujan): the linker cannot run without ONE thing from the graph --
    # path-bearing route records, its edge destination (``_get_route_symbols``
    # -> ``route_of``). The client side has two readers: a disk scan, which
    # needs no pass, and ``_http_client_instances``, which reads the
    # unresolved calls, the class and field symbols, the edges of imports to
    # files and the import tables the javascript and python analyzers state. A
    # run without those analyzers still links what the scan finds (a Ruby
    # client, an Elm one), so they are no clause of their own. Both ``route_of``
    # arms trace to a HOST analyzer: markers minted via ``make_route_symbol``,
    # and framework-YAML concepts enriched onto a host record's
    # decorators/annotations or UsageContext (the enrichment is not a pass).
    # Derived, not restated: test_depends_on_producer_sets.py. ``elm`` is
    # absent although .elm files are scanned for CLIENT calls: no elm pass
    # emits a route.
    depends_on=[[
        "clojure", "csharp", "elixir", "fsharp", "go", "groovy", "java",
        "javascript", "kotlin", "php", "play-routes", "python", "r", "ruby",
        "rust", "scala", "swift",
    ]],
    activation=always_on_unreviewed(),
)
def http_linker(ctx: LinkerContext) -> LinkerResult:
    """HTTP linker for registry-based dispatch.

    This wraps link_http() to use the LinkerContext/LinkerResult interface.
    Extracts route symbols from ctx and delegates to the core linking logic.
    """
    route_symbols = _get_route_symbols(ctx)
    # Imported here: the reader is built from this module's own readers.
    from ._http_client_instances import ClientInstances

    result = link_http(ctx.repo_root, route_symbols, ClientInstances(ctx))

    return LinkerResult(
        symbols=result.symbols,
        edges=result.edges,
        run=result.run,
    )
