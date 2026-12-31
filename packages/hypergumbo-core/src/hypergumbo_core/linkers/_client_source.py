# SPDX-License-Identifier: AGPL-3.0-or-later
"""Infrastructure linker helper: one Python file, read for the HTTP clients it makes.

Two linkers ask where the receiver of ``client.get(url)`` comes from:
``in_process_client`` for a client that runs the application itself, and
``http`` (through ``_http_client_instances``) for one that calls a server.
Both need the same facts of the file, and must agree on which ``httpx`` client
is whose, so the reading is here once: the calls by the position of the
method's name (``callee_token``, the position the graph states), what each
import binds, what each name is assigned, and the string an expression makes.

A name is followed to the ONE expression bound to it. A name bound twice, or
by a form with no expression of its own (a loop target, a tuple), has none.
"""

from __future__ import annotations

import ast
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

from ._name_args import ConstantResolver
from ._text_filters import read_source_bytes

FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef

#: The ``httpx`` classes whose instances run an application when they are
#: built with one, and call a server when they are not.
HTTPX_TYPES = frozenset({"httpx.Client", "httpx.AsyncClient"})
_APP_TRANSPORTS = frozenset({"ASGITransport", "WSGITransport"})

#: A part of a string that is not known.
UNKNOWN_PART = "{}"


@dataclass
class ClientSource:
    """What the linkers read in one file."""

    constants: ConstantResolver
    #: Every method call, by the position of the method's name
    #: (``callee_token``): the call and its receiver.
    calls: dict[tuple[int, int], tuple[ast.Call, ast.expr]] = field(default_factory=dict)
    #: Every function, by the line of its ``def``.
    functions: dict[int, FunctionNode] = field(default_factory=dict)
    #: The dotted name each import binds a local one to.
    imported: dict[str, str] = field(default_factory=dict)
    #: Every name an import binds, a relative one too; ``*`` for a star import.
    import_names: set[str] = field(default_factory=set)
    #: What each module-level name is assigned, one entry an assignment.
    module_values: dict[str, list[ast.expr]] = field(default_factory=dict)
    #: What each field (``self.name``) is assigned, one entry an assignment.
    field_values: dict[str, list[ast.expr]] = field(default_factory=dict)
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

    def bound_to(
        self, receiver: ast.expr, function: FunctionNode | None,
    ) -> list[ast.expr | None]:
        """What a call's receiver holds, one entry a binding: the expression
        itself, what the calling function (else the module) binds the name to,
        what the file's classes assign the field. None for a parameter."""
        if isinstance(receiver, ast.Name):
            if function is not None:
                bound = values_bound_to(receiver.id, function)
                if bound or receiver.id in {
                    node.arg for node in ast.walk(function.args) if isinstance(node, ast.arg)
                }:
                    return bound
            return [*self.module_values.get(receiver.id, [])]
        if isinstance(receiver, ast.Attribute):
            is_field = isinstance(receiver.value, ast.Name) and receiver.value.id == "self"
            return [*self.field_values.get(receiver.attr, [])] if is_field else []
        return [receiver]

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
            return self.constants.resolve(node.id) or UNKNOWN_PART
        if isinstance(node, ast.FormattedValue):
            return self.text(node.value)
        if isinstance(node, ast.JoinedStr):
            return "".join(self.text(part) for part in node.values)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return self.text(node.left) + self.text(node.right)
        return UNKNOWN_PART


def own_nodes(function: FunctionNode) -> Iterator[ast.AST]:
    """Every node of a function's body that is not in a function or class
    nested in it."""
    waiting: list[ast.AST] = list(function.body)
    while waiting:
        node = waiting.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            waiting.extend(ast.iter_child_nodes(node))


def values_bound_to(name: str, function: FunctionNode) -> list[ast.expr | None]:
    """What the function binds ``name`` to, one entry a binding: the value of a
    plain assignment or of a ``with``, ``None`` for any other form."""
    known: dict[ast.AST, ast.expr] = {}
    for node in own_nodes(function):
        if isinstance(node, ast.Assign):
            known.update((target, node.value) for target in node.targets)
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            known[node.target] = node.value
        elif isinstance(node, ast.withitem) and node.optional_vars is not None:
            known[node.optional_vars] = node.context_expr
    return [
        known.get(node) for node in own_nodes(function)
        if isinstance(node, ast.Name) and node.id == name and not isinstance(node.ctx, ast.Load)
    ]


def parse_client_source(path: Path) -> ClientSource | None:
    """The file's :class:`ClientSource`; ``None`` when it cannot be read or parsed."""
    try:
        data = read_source_bytes(path)
        with warnings.catch_warnings():
            # The scanned code's own (an invalid escape), not this tool's.
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(data)
    except (OSError, SyntaxError, ValueError):
        return None
    source = ClientSource(ConstantResolver(data.decode("utf-8", "ignore"), "python"))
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
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name):
                    if target.value.id == "self":
                        source.field_values.setdefault(target.attr, []).append(node.value)
            if source.is_app_transport(node.value):
                source.app_transports.update(
                    target.id for target in targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            name = node.func
            source.calls[
                (name.end_lineno or 0, (name.end_col_offset or 0) - len(name.attr.encode()))
            ] = (node, name.value)
    source.httpx_clients = [
        source.runs_an_app(node) for node in nodes
        if isinstance(node, ast.Call) and source.dotted(node.func) in HTTPX_TYPES
    ]
    return source
