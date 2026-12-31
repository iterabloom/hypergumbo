# SPDX-License-Identifier: AGPL-3.0-or-later
"""Framework linker: a test client's request to the handler that answers it, in the same process.

``client = TestClient(app); client.post("/api/orders")`` runs ``create_order``
and nothing in the code names it: the analyzer sees a method of a library
class. This pass links the caller to the handler with a ``calls`` edge, so a
handler's tests are in its reverse slice and count for it in
``test-coverage``.

The rule
--------
A request is an unresolved call of an HTTP verb whose RECEIVER is a client
that runs the application itself. The receiver's type is the graph's, never a
variable's name (``client.get("k")`` is also a key-value read, and a load
generator's ``self.client`` calls another machine):

- the module slot of the stub, where the analyzer typed the receiver (a local,
  a ``with ... as``, an annotated parameter, ``TestClient(app).get(..)``);
- else the callable that made the receiver (``receiver_produced_by``: a
  module-level client), read through the caller file's own imports, so an
  alias is followed. ``test_client`` is the exception: it is the method of a
  Flask or Quart application that makes one, and is taken for that when the
  repository declares no callable of that name.

An ``httpx`` client is one of these only when it is built with the
application (``app=``, or an ASGI / WSGI transport); every ``httpx`` client
the caller's file builds has to be, or none is taken.

The URL is read from the syntax tree at the stub's callee token: a string, a
module constant, an f-string or a sum of those, where a part that is not known
stands for one path segment. Method and path are matched by the HTTP linker's
matcher (``http._only_endpoint_of``) against the Python routes of the tree
(the client runs the application in its own process), and the edge is made
only when ONE endpoint answers. Two applications of a tree that serve one path
give no edge: nothing here says which of them the client was built with.

The edge
--------
Its source is the calling function, not a call-site node as in the HTTP linker:
the walk of ``test-coverage`` follows calls, and a request in process is one.
Its target is the handler and never the route's marker. A marker whose handler
carries no path of its own is followed over the ``dispatches_to`` edge of the
route-handler linker, hence the priority after it; a class-based view answers
with its own method of the verb's name. The stub stays: the client library's
method is called too.

What it does not read
---------------------
A client that is a field (``self.client``) or an unannotated parameter, a prefix given at
``include_router``, a path from ``reverse()`` or ``url_for()``, and clients of
languages other than Python: each gives no edge.
"""

from __future__ import annotations

import ast
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from .. import resolved_by
from ..ir import (
    PASS_VERSION,
    AnalysisRun,
    Edge,
    Symbol,
    callee_tokens,
    make_pass_id,
    target_module_slot,
)
from ..pass_silence import silence_reason_for_candidates
from ..routes import is_route
from ._name_args import ConstantResolver
from ._text_filters import read_source_bytes
from .http import _extract_path_from_url, _only_endpoint_of, _route_table
from .method_call_recovery import parse_unresolved_name
from .registry import LinkerActivation, LinkerContext, LinkerResult, register_linker

PASS_ID = make_pass_id("in-process-client-linker")

_VERBS = frozenset({"get", "post", "put", "patch", "delete", "head", "options"})

#: The classes whose instances call an application in their own process.
_CLIENT_TYPES = frozenset({
    "fastapi.testclient.TestClient",
    "starlette.testclient.TestClient",
    "flask.testing.FlaskClient",
    "django.test.Client",
    "django.test.AsyncClient",
    "rest_framework.test.APIClient",
})

#: ... and the ones whose instances do when they are built with it.
_HTTPX_TYPES = frozenset({"httpx.Client", "httpx.AsyncClient"})
_APP_TRANSPORTS = frozenset({"ASGITransport", "WSGITransport"})

#: The method of a Flask or Quart application that makes its client.
_CLIENT_FACTORY = "test_client"

_CLIENT_MODULES = frozenset(
    name.rpartition(".")[0] for name in _CLIENT_TYPES | _HTTPX_TYPES)

#: A part of a URL that is not known, and one that does not start its segment:
#: it may carry a query string (``f"/orders{query}"``).
_UNKNOWN = "{}"
_UNKNOWN_INSIDE_A_SEGMENT = re.compile(r"[^/]\{\}")

#: A string at the site, or one read through a constant of the same module.
_CONFIDENCE = 0.9


@dataclass
class _Source:
    """What the pass reads in one caller's file."""

    constants: ConstantResolver
    #: Every method call, by the position of the method's name (``callee_token``).
    calls: dict[tuple[int, int], ast.Call] = field(default_factory=dict)
    #: The dotted name each import binds a local one to.
    imported: dict[str, str] = field(default_factory=dict)
    #: The names assigned a transport that runs an application.
    app_transports: set[str] = field(default_factory=set)
    #: For each ``httpx`` client built in the file: whether it runs one.
    httpx_clients: list[bool] = field(default_factory=list)

    def dotted(self, node: ast.expr) -> str:
        """The imported thing an expression names (``httpx.Client``), or ``""``."""
        if isinstance(node, ast.Name):
            return self.imported.get(node.id, "")
        if isinstance(node, ast.Attribute):
            owner = self.dotted(node.value)
            return f"{owner}.{node.attr}" if owner else ""
        return ""

    def is_app_transport(self, node: ast.expr) -> bool:
        if isinstance(node, ast.Name):
            return node.id in self.app_transports
        return (isinstance(node, ast.Call)
                and self.dotted(node.func).rpartition(".")[2] in _APP_TRANSPORTS)

    def runs_an_app(self, client: ast.Call) -> bool:
        """Whether an ``httpx`` client is built with an application to call."""
        return any(
            keyword.arg == "app"
            or (keyword.arg == "transport" and self.is_app_transport(keyword.value))
            for keyword in client.keywords
        )

    def text(self, node: ast.expr) -> str:
        """The string an expression makes, ``{}`` for each part not known."""
        if isinstance(node, ast.Constant):
            return str(node.value)
        if isinstance(node, ast.Name):
            return self.constants.resolve(node.id) or _UNKNOWN
        if isinstance(node, ast.FormattedValue):
            return self.text(node.value)
        if isinstance(node, ast.JoinedStr):
            return "".join(self.text(part) for part in node.values)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return self.text(node.left) + self.text(node.right)
        return _UNKNOWN

    def requested_path(self, call: ast.Call) -> str | None:
        """The path a request names, or ``None`` when it is not read."""
        urls = call.args[:1] or [
            keyword.value for keyword in call.keywords if keyword.arg in ("url", "path")]
        path = _extract_path_from_url(self.text(urls[0])) if urls else None
        if not path or not path.startswith("/") or _UNKNOWN_INSIDE_A_SEGMENT.search(path):
            return None
        return path


def _read_source(path: Path) -> _Source | None:
    """The file's :class:`_Source`; ``None`` when it cannot be read or parsed."""
    try:
        data = read_source_bytes(path)
        tree = ast.parse(data)
    except (OSError, SyntaxError, ValueError):
        return None
    source = _Source(ConstantResolver(data.decode("utf-8", "ignore"), "python"))
    nodes = list(ast.walk(tree))
    for node in nodes:
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                source.imported[alias.asname or alias.name] = f"{node.module}.{alias.name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.partition(".")[0]
                source.imported[alias.asname or top] = alias.name if alias.asname else top
    for node in nodes:
        if isinstance(node, ast.Assign) and source.is_app_transport(node.value):
            source.app_transports.update(
                target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            name = node.func
            source.calls[
                (name.end_lineno or 0, (name.end_col_offset or 0) - len(name.attr.encode()))
            ] = node
    source.httpx_clients = [
        source.runs_an_app(node) for node in nodes
        if isinstance(node, ast.Call) and source.dotted(node.func) in _HTTPX_TYPES
    ]
    return source


class _Tree:
    """The graph's side of the rule: its callers, clients and handlers."""

    def __init__(self, ctx: LinkerContext) -> None:
        self._root = ctx.repo_root
        self._sources: dict[str, _Source | None] = {}
        self.by_id: dict[str, Symbol] = {symbol.id: symbol for symbol in ctx.symbols}
        # In process: a Python client reaches the routes of Python code.
        routes = [s for s in ctx.symbols if is_route(s) and s.host_language == "python"]
        self.routes = _route_table(routes)
        self.makes_flask_clients = not any(
            symbol.name.rpartition(".")[2] == _CLIENT_FACTORY for symbol in ctx.symbols)
        #: The files that import something from a client's module.
        self._importers: set[str] = set()
        #: What a route's marker dispatches to, and what a routed class contains.
        self._below: dict[str, set[str]] = {route.id: set() for route in routes}
        for edge in ctx.edges:
            meta = edge.meta or {}
            if edge.edge_type == "imports":
                if target_module_slot(edge.dst, edge.dst_ref) in _CLIENT_MODULES:
                    self._importers.add(self._path_of(edge.src))
            elif edge.src in self._below and (edge.edge_type == "contains" or (
                meta.get("dispatch_kind") == "route" and not meta.get("disambiguation_fallback")
            )):
                self._below[edge.src].add(edge.dst)

    def _path_of(self, symbol_id: str) -> str:
        symbol = self.by_id.get(symbol_id)
        return symbol.path if symbol is not None else ""

    def source(self, path: str) -> _Source | None:
        """The file's :class:`_Source`, read once."""
        if path not in self._sources:
            self._sources[path] = _read_source(self._root / path)
        return self._sources[path]

    def receiver_is_client(self, stub: Edge, caller: Symbol) -> bool:
        """Whether the stub's receiver runs the application (module docstring)."""
        made_by = (stub.meta or {}).get("receiver_produced_by")
        receiver = target_module_slot(stub.dst, stub.dst_ref)
        if made_by == _CLIENT_FACTORY:
            return self.makes_flask_clients
        if made_by and caller.path in self._importers:
            source = self.source(caller.path)
            receiver = source.imported.get(str(made_by), "") if source else ""
        if receiver in _HTTPX_TYPES:
            source = self.source(caller.path)
            return bool(source and source.httpx_clients and all(source.httpx_clients))
        return receiver in _CLIENT_TYPES

    def handler(self, path: str, verb: str) -> Symbol | None:
        """The one function or method that answers a request, or ``None``."""
        found = _only_endpoint_of(path, self.routes, verb.upper())
        if found is not None and (found.meta or {}).get("framework_role") == "route":
            found = self._only_below(found)
        if found is not None and found.kind == "class":
            found = self._only_below(found, verb)
        return found

    def _only_below(self, symbol: Symbol, name: str = "") -> Symbol | None:
        """The one symbol that ``symbol`` dispatches to or contains, by its
        short name when one is given."""
        found = [
            below for below_id in self._below[symbol.id]
            if (below := self.by_id.get(below_id)) is not None
            and (not name or below.name.rpartition(".")[2] == name)
        ]
        return found[0] if len(found) == 1 else None


def link_requests(ctx: LinkerContext, run: AnalysisRun) -> list[Edge]:
    """The edges of the rule (module docstring)."""
    stubs = [
        edge for edge in ctx.edges
        if edge.edge_type == "calls" and not edge.is_resolved
        and edge.dst.startswith("python:") and parse_unresolved_name(edge.dst) in _VERBS
    ]
    if not stubs:
        # The run says it had no file to read.
        return []
    tree = _Tree(ctx)
    edges: list[Edge] = []
    requests: list[ast.Call] = []
    for stub in stubs:
        caller = tree.by_id.get(stub.src)
        if caller is None or not tree.receiver_is_client(stub, caller):
            continue
        source = tree.source(caller.path)
        for token in callee_tokens(stub) or []:
            call = source.calls.get(token) if source else None
            if source is None or call is None:
                continue
            requests.append(call)
            path = source.requested_path(call)
            handler = tree.handler(path, parse_unresolved_name(stub.dst) or "") if path else None
            if handler is None:
                continue
            edges.append(Edge.create(
                src=caller.id, dst=handler.id, edge_type="calls", line=token[0],
                confidence=_CONFIDENCE, origin=PASS_ID, origin_run_id=run.execution_id,
                evidence_type="ast_call_direct", resolved_by=resolved_by.KEY_MATCH,
                derived_from=[stub.id, handler.id],
                meta={"protocol": "http", "url_path": path, "detection_pattern": "http_url"},
            ))
    run.silence_reason = silence_reason_for_candidates(requests)
    return edges


@register_linker(
    "in-process-client-linker",
    priority=62,  # After route-handler-linker (60), whose edges name a marker's handler.
    description=(
        "Links a request made through an in-process test client (FastAPI / "
        "Starlette TestClient, Flask test_client, Django and DRF clients, an "
        "httpx client built with the app) to the handler that answers it."
    ),
    # Always on: the client's type in the stub is the evidence the framework
    # is there, and a manifest may not name it.
    activation=LinkerActivation(always=True),
    # The stubs, their receivers' types and the routes are all Python's.
    depends_on=[["python"]],
)
def link_in_process_client(ctx: LinkerContext) -> LinkerResult:
    """See the module docstring for the rule."""
    start_time = time.time()
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)
    edges = link_requests(ctx, run)
    run.duration_ms = int((time.time() - start_time) * 1000)
    return LinkerResult(symbols=[], edges=edges, run=run)
