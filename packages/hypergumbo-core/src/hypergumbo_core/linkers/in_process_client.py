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
  module-level client), read at the one assignment of the name through the
  caller file's own imports, so an alias is followed and ``docker.Client()``
  is not Django's ``Client``. ``test_client`` is the exception: it is the method of a
  Flask or Quart application that makes one, and is taken for that when the
  repository declares no callable of that name;
- else, for a parameter of a pytest test or fixture, the fixture pytest gives
  it: the one of that name (or that ``name=``) in the test's class, else in the
  file, else in the nearest ``conftest.py`` up the tree. One of these files
  that imports the name, or imports ``*``, ends the search: the fixture is
  another module's, which is not read. A fixture counts when the one value it returns
  or yields is a call that makes a client, a local bound once to such a call
  (``with TestClient(app) as c: yield c``), or a parameter given one in turn.
  A parameter the function rebinds or ``parametrize`` fills is not read.

An ``httpx`` client is one of these only when it is built with the
application (``app=``, or an ASGI / WSGI transport); every ``httpx`` client
the caller's file builds has to be, or none is taken.

The URL is read from the syntax tree at the stub's callee token: a string, a
module constant, an f-string or a sum of those, where a part that is not known
stands for one path segment. Method and path are matched by the HTTP linker's
matcher (``http._only_endpoint_of``) against the Python routes of the tree
(the client runs the application in its own process), and the edge is made
only when ONE endpoint answers. Two applications of a tree that serve one path
give no edge: nothing here says which of them the client was built with. That
holds where both applications' routes are in the graph; when only one's are,
its handler is taken for the other's too. A route that starts with a parameter
is never taken: a router's own ``/{user_id}`` fits any one-segment path until
the prefix it is mounted under is known.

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
A client that is a field (``self.client``), a client from a plugin's fixture
(pytest-django's ``client``) or from a helper a fixture calls, a prefix given at
``include_router``, a path from ``reverse()`` or ``url_for()``, and clients of
languages other than Python: each gives no edge.
"""

from __future__ import annotations

import ast
import re
import time
import warnings
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path, PurePath
from typing import Iterator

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
from ._concept_utils import has_concept
from ._name_args import ConstantResolver
from ._text_filters import read_source_bytes
from .http import _extract_path_from_url, _only_endpoint_of, _route_table
from .method_call_recovery import parse_unresolved_name
from .registry import LinkerActivation, LinkerContext, LinkerResult, register_linker

PASS_ID = make_pass_id("in-process-client-linker")

_FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef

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

#: A route nothing literal of which says that it answers a request: a router's
#: own ``/{user_id}`` takes any one-segment path until the prefix it is mounted
#: under is known.
_STARTS_WITH_A_PARAMETER = re.compile(r"/?[<{:]")

#: A string at the site, or one read through a constant of the same module.
_CONFIDENCE = 0.9


@dataclass
class _Source:
    """What the pass reads in one caller's file."""

    constants: ConstantResolver
    #: Every method call, by the position of the method's name
    #: (``callee_token``): the call and its receiver.
    calls: dict[tuple[int, int], tuple[ast.Call, ast.expr]] = field(default_factory=dict)
    #: Every function, by the line of its ``def``.
    functions: dict[int, _FunctionNode] = field(default_factory=dict)
    #: The dotted name each import binds a local one to.
    imported: dict[str, str] = field(default_factory=dict)
    #: Every name an import binds, a relative one too; ``*`` for a star import.
    import_names: set[str] = field(default_factory=set)
    #: What each module-level name is assigned, one entry an assignment.
    module_values: dict[str, list[ast.expr]] = field(default_factory=dict)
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

    def maker(self, receiver: ast.expr, short_name: str) -> str:
        """The dotted name of the callable whose result a module-level name
        holds, given its short one; ``""`` when the name is assigned more than
        once, or by another callable."""
        values = self.module_values.get(receiver.id, []) if isinstance(receiver, ast.Name) else []
        if len(values) != 1 or not isinstance(values[0], ast.Call):
            return ""
        made_by = values[0].func
        stated = made_by.attr if isinstance(made_by, ast.Attribute) else getattr(made_by, "id", "")
        return self.dotted(made_by) if stated == short_name else ""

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


def _own_nodes(function: _FunctionNode) -> Iterator[ast.AST]:
    """Every node of a function's body that is not in a function or class
    nested in it."""
    waiting: list[ast.AST] = list(function.body)
    while waiting:
        node = waiting.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            waiting.extend(ast.iter_child_nodes(node))


def _values_bound_to(name: str, function: _FunctionNode) -> list[ast.expr | None]:
    """What the function binds ``name`` to, one entry a binding: the value of a
    plain assignment or of a ``with``, ``None`` for any other form."""
    known: dict[ast.AST, ast.expr] = {}
    for node in _own_nodes(function):
        if isinstance(node, ast.Assign):
            known.update((target, node.value) for target in node.targets)
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            known[node.target] = node.value
        elif isinstance(node, ast.withitem) and node.optional_vars is not None:
            known[node.optional_vars] = node.context_expr
    return [
        known.get(node) for node in _own_nodes(function)
        if isinstance(node, ast.Name) and node.id == name and not isinstance(node.ctx, ast.Load)
    ]


def _is_given(name: str, function: _FunctionNode) -> bool:
    """Whether pytest gives the function a fixture under ``name``: a parameter
    no ``parametrize`` names."""
    args = function.args
    named = {
        word for decorator in function.decorator_list for node in ast.walk(decorator)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        for word in re.split(r"[\s,]+", node.value)
    }
    return name not in named and any(
        arg.arg == name for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs))


def _fixture_name(fixture: Symbol) -> str:
    """The name tests ask for a fixture by: its ``name=``, else the function's."""
    for decorator in (fixture.meta or {}).get("decorators", []):
        stated = (decorator.get("kwargs") or {}).get("name")
        if isinstance(stated, str):
            return stated
    return fixture.name.rpartition(".")[2]


def _class_of(symbol: Symbol) -> str:
    """The class a method is defined in, by name; ``""`` for a function."""
    return symbol.name.rpartition(".")[0]


def _parse_client_source(path: Path) -> _Source | None:
    """The file's :class:`_Source`; ``None`` when it cannot be read or parsed."""
    try:
        data = read_source_bytes(path)
        with warnings.catch_warnings():
            # The scanned code's own (an invalid escape), not this tool's.
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(data)
    except (OSError, SyntaxError, ValueError):
        return None
    source = _Source(ConstantResolver(data.decode("utf-8", "ignore"), "python"))
    nodes = list(ast.walk(tree))
    for statement in tree.body:
        if isinstance(statement, (ast.Assign, ast.AnnAssign)) and statement.value is not None:
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    source.module_values.setdefault(target.id, []).append(statement.value)
    for node in nodes:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            source.import_names.update(alias.asname or alias.name for alias in node.names)
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                source.imported[alias.asname or alias.name] = f"{node.module}.{alias.name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.partition(".")[0]
                source.imported[alias.asname or top] = alias.name if alias.asname else top
    for node in nodes:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            source.functions[node.lineno] = node
        elif isinstance(node, ast.Assign) and source.is_app_transport(node.value):
            source.app_transports.update(
                target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            name = node.func
            source.calls[
                (name.end_lineno or 0, (name.end_col_offset or 0) - len(name.attr.encode()))
            ] = (node, name.value)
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
        self.routes = [
            route for route in _route_table(
                [s for s in ctx.symbols if is_route(s) and s.host_language == "python"])
            if not _STARTS_WITH_A_PARAMETER.match(route[0])
        ]
        # A fixture of that name is asked for, never called.
        self.makes_flask_clients = not any(
            symbol.name.rpartition(".")[2] == _CLIENT_FACTORY
            and not has_concept(symbol, "test_fixture") for symbol in ctx.symbols)
        #: The pytest fixtures, by file, the class that defines them (``""``
        #: for the module) and the name tests ask for them by.
        self._fixtures: dict[tuple[str, str, str], list[Symbol]] = {}
        for symbol in ctx.symbols:
            if symbol.language == "python" and has_concept(symbol, "test_fixture"):
                self._fixtures.setdefault(
                    (symbol.path, _class_of(symbol), _fixture_name(symbol)), []).append(symbol)
        self._fixture_names = {name for _path, _class, name in self._fixtures}
        #: The names a class of a file defines a fixture under.
        self._class_fixtures = {
            (path, name) for path, owner, name in self._fixtures if owner}
        self._handlers: dict[tuple[str, str], Symbol | None] = {}
        self._gives_client: dict[str, bool] = {}
        #: The files that import something from a client's module.
        self._importers: set[str] = set()
        #: What a route's marker dispatches to, and a class's methods named
        #: for a verb.
        self._below: dict[str, set[str]] = defaultdict(set)
        for edge in ctx.edges:
            meta = edge.meta or {}
            if edge.edge_type == "imports":
                if target_module_slot(edge.dst, edge.dst_ref) in _CLIENT_MODULES:
                    importer = self.by_id.get(edge.src)
                    self._importers.add(importer.path if importer else "")
            elif edge.edge_type == "contains":
                member = self.by_id.get(edge.dst)
                if member is not None and member.name.rpartition(".")[2] in _VERBS:
                    self._below[edge.src].add(edge.dst)
            elif meta.get("dispatch_kind") == "route" and not meta.get("disambiguation_fallback"):
                self._below[edge.src].add(edge.dst)

    def parsed_caller_file(self, path: str) -> _Source | None:
        """The file's :class:`_Source`, read once."""
        if path not in self._sources:
            self._sources[path] = _parse_client_source(self._root / path)
        return self._sources[path]

    def _code_of(self, symbol: Symbol) -> tuple[_Source | None, _FunctionNode | None]:
        source = self.parsed_caller_file(symbol.path)
        line = symbol.span.start_line if symbol.span else 0
        return source, source.functions.get(line) if source else None

    def may_be_client(self, stub: Edge, caller: Symbol) -> bool:
        """Whether the graph's own facts leave the stub's receiver a client:
        asked before the caller's file is read."""
        made_by = (stub.meta or {}).get("receiver_produced_by")
        if made_by == _CLIENT_FACTORY:
            return self.makes_flask_clients
        if made_by and caller.path in self._importers:
            return True
        return target_module_slot(stub.dst, stub.dst_ref) in _CLIENT_TYPES | _HTTPX_TYPES

    def is_client(self, stub: Edge, source: _Source, receiver: ast.expr) -> bool:
        """Whether a receiver that may be one runs the application."""
        made_by = (stub.meta or {}).get("receiver_produced_by")
        if made_by == _CLIENT_FACTORY:
            return True
        kind = (source.maker(receiver, str(made_by)) if made_by
                else target_module_slot(stub.dst, stub.dst_ref))
        if kind in _HTTPX_TYPES:
            return bool(source.httpx_clients) and all(source.httpx_clients)
        return kind in _CLIENT_TYPES

    def may_be_given_client(self, caller: Symbol) -> bool:
        """Whether pytest gives the caller some fixture of the tree: asked
        before its file is read."""
        meta = caller.meta or {}
        return (has_concept(caller, "test_function") or has_concept(caller, "test_fixture")) and any(
            parameter.get("name") in self._fixture_names
            for parameter in meta.get("parameters", []))

    def is_given_client(self, taker: Symbol, receiver: ast.expr) -> bool:
        """Whether ``receiver`` is a parameter of ``taker``, a test or a
        fixture, that pytest fills with a client."""
        _source, function = self._code_of(taker)
        if (
            function is None or not isinstance(receiver, ast.Name)
            or not _is_given(receiver.id, function) or _values_bound_to(receiver.id, function)
        ):
            return False
        name, owner = receiver.id, _class_of(taker)
        conftests = [str(up / "conftest.py") for up in PurePath(taker.path).parents]
        places = [(taker.path, owner)] if owner else []
        for path, within in [*places, *((path, "") for path in (taker.path, *conftests))]:
            # A fixture that takes its own name overrides an outer one with it.
            nearest = [
                fixture for fixture in self._fixtures.get((path, within, name), [])
                if fixture.id != taker.id
            ]
            if nearest:
                return len(nearest) == 1 and self._fixture_gives_client(nearest[0])
            if within:
                # Another class of the file may be this one's base.
                if (path, name) in self._class_fixtures:
                    return False
                continue
            source = self.parsed_caller_file(path)
            if source is not None and source.import_names & {name, "*"}:
                # The name is a fixture of the module it comes from.
                return False
        return False

    def _fixture_gives_client(self, fixture: Symbol) -> bool:
        """Whether the one value a fixture returns or yields is a client."""
        if fixture.id not in self._gives_client:
            # Held while it is decided: two fixtures that take each other end.
            self._gives_client[fixture.id] = False
            self._gives_client[fixture.id] = self._read_fixture(fixture)
        return self._gives_client[fixture.id]

    def _read_fixture(self, fixture: Symbol) -> bool:
        source, function = self._code_of(fixture)
        if source is None or function is None:
            return False
        given = [
            node.value for node in _own_nodes(function)
            if isinstance(node, (ast.Return, ast.Yield)) and node.value is not None
        ]
        if len(given) != 1:
            return False
        value: ast.expr | None = given[0]
        if isinstance(value, ast.Name):
            bound = _values_bound_to(value.id, function)
            if not bound:
                return self.is_given_client(fixture, value)
            value = bound[0] if len(bound) == 1 else None
        if not isinstance(value, ast.Call):
            return False
        if isinstance(value.func, ast.Attribute) and value.func.attr == _CLIENT_FACTORY:
            return self.makes_flask_clients
        made = source.dotted(value.func)
        return made in _CLIENT_TYPES or (made in _HTTPX_TYPES and source.runs_an_app(value))

    def handler(self, path: str, verb: str) -> Symbol | None:
        """The one function or method that answers a request, or ``None``."""
        if (path, verb) not in self._handlers:
            self._handlers[path, verb] = self._find_handler(path, verb)
        return self._handlers[path, verb]

    def _find_handler(self, path: str, verb: str) -> Symbol | None:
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
        if caller is None:
            continue
        typed, given = tree.may_be_client(stub, caller), tree.may_be_given_client(caller)
        if not typed and not given:
            continue
        source = tree.parsed_caller_file(caller.path)
        for token in callee_tokens(stub) or []:
            found = source.calls.get(token) if source else None
            if source is None or found is None:
                continue
            call, receiver = found
            if not (
                (typed and tree.is_client(stub, source, receiver))
                or (given and tree.is_given_client(caller, receiver))
            ):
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
