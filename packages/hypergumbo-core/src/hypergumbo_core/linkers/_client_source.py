# SPDX-License-Identifier: AGPL-3.0-or-later
"""Infrastructure linker helper: one Python file, read for the clients it makes.

Three linkers ask where the receiver of ``client.get(url)`` comes from:
``in_process_client`` for an HTTP client that runs the application itself,
``http`` (through ``_http_client_instances``) for one that calls a server, and
``message_queue`` (through ``_mqtt_sites``) for an MQTT client. They need the
same facts of the file, and the first two must agree on which ``httpx`` client
is whose, so the reading is here once: the calls by the position of the
method's name (``callee_token``, the position the graph states), what each
import binds, what each name is assigned, and the string an expression makes.

A name is followed to the ONE expression bound to it. A name bound twice, or
by a form with no expression of its own (a loop target, a tuple), has none. A
module-level name is bound by every statement outside a function or a class, an
``if`` or a ``try`` included, and by a function that declares it ``global``. A
field is bound by the class whose methods assign it: ``self.client`` of two
classes of a file are two fields.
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
#: The transport that answers from a function and sends nothing.
_MOCK_TRANSPORT = "MockTransport"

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
    #: What each module-level name is bound to, one entry a binding.
    module_values: dict[str, list[ast.expr | None]] = field(default_factory=dict)
    #: What each field (``self.name``) is assigned, one entry an assignment,
    #: by the first line of the class and the field's name.
    field_values: dict[tuple[int, str], list[ast.expr | None]] = field(default_factory=dict)
    #: Every assignment to a member of a thing (``client.on_message = f``).
    member_values: list[tuple[ast.Attribute, ast.expr]] = field(default_factory=list)
    #: The first and the last line of each class.
    classes: list[tuple[int, int]] = field(default_factory=list)
    #: The clients whose ``base_url`` is assigned after they are made: the
    #: line, and the client as written.
    rebased: list[tuple[int, str]] = field(default_factory=list)
    #: The class of the ``httpx`` transport each name is assigned.
    transports: dict[str, str] = field(default_factory=dict)
    #: For each ``httpx`` client built in the file: whether it runs one.
    httpx_clients: list[bool] = field(default_factory=list)
    #: What each function asked about binds, by its line: none for a parameter.
    _bound_in: dict[int, dict[str, list[ast.expr | None]]] = field(default_factory=dict)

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

    def _names_in(self, function: FunctionNode) -> dict[str, list[ast.expr | None]]:
        """What a function binds each name to; nothing for a parameter."""
        if function.lineno not in self._bound_in:
            self._bound_in[function.lineno] = {
                **{node.arg: [] for node in ast.walk(function.args) if isinstance(node, ast.arg)},
                **_bindings(function)}
        return self._bound_in[function.lineno]

    def bound_to(
        self, receiver: ast.expr, function: FunctionNode | None,
    ) -> list[ast.expr | None]:
        """What a call's receiver holds, one entry a binding: the expression
        itself, what the calling function (else the module) binds the name to,
        what the file's classes assign the field. None for a parameter."""
        if isinstance(receiver, ast.Name):
            if function is not None and receiver.id in self._names_in(function):
                return self._names_in(function)[receiver.id]
            return self.module_values.get(receiver.id, [])
        if isinstance(receiver, ast.Attribute):
            is_field = isinstance(receiver.value, ast.Name) and receiver.value.id == "self"
            field_of = (self.class_at(receiver.lineno), receiver.attr)
            return self.field_values.get(field_of, []) if is_field else []
        return [receiver]

    def binding_function(self, name: ast.Name) -> FunctionNode | None:
        """The innermost function around a name that binds it; ``None`` when
        the module does, or nothing."""
        around = [function for function in self.functions.values()
                  if function.lineno <= name.lineno <= (function.end_lineno or 0)
                  and name.id in self._names_in(function)]
        return max(around, key=lambda function: function.lineno, default=None)

    def is_rebased(self, receiver: ast.expr, function: FunctionNode | None) -> bool:
        """Whether the ``base_url`` of what a receiver names is assigned where
        that is the same thing: in the function that binds the name, in the
        class of the field, anywhere for a module-level name."""
        written = ast.unparse(receiver)
        lines = [line for line, named in self.rebased if named == written]
        if isinstance(receiver, ast.Attribute):
            return self.class_at(receiver.lineno) in {self.class_at(line) for line in lines}
        if (function is not None and isinstance(receiver, ast.Name)
                and receiver.id in self._names_in(function)):
            return any(function.lineno <= line <= (function.end_lineno or 0) for line in lines)
        return bool(lines)

    def class_at(self, line: int) -> int:
        """The first line of the innermost class around a line; 0 for none."""
        return max((first for first, last in self.classes if first <= line <= last), default=0)

    def transport(self, node: ast.expr) -> str:
        """The class of the ``httpx`` transport an expression is, or ``""``."""
        if isinstance(node, ast.Name):
            return self.transports.get(node.id, "")
        made = self.dotted(node.func).rpartition(".")[2] if isinstance(node, ast.Call) else ""
        return made if made in _APP_TRANSPORTS or made == _MOCK_TRANSPORT else ""

    def _transport_of(self, client: ast.Call) -> str:
        return next((self.transport(keyword.value) for keyword in client.keywords
                     if keyword.arg == "transport"), "")

    def runs_an_app(self, client: ast.Call) -> bool:
        """Whether an ``httpx`` client is built with an application to call."""
        return (any(keyword.arg == "app" for keyword in client.keywords)
                or self._transport_of(client) in _APP_TRANSPORTS)

    def calls_no_server(self, client: ast.Call) -> bool:
        """Whether a client's requests stay in the process."""
        return self.runs_an_app(client) or self._transport_of(client) == _MOCK_TRANSPORT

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


def own_nodes(scope: FunctionNode | ast.Module) -> Iterator[ast.AST]:
    """Every node of a scope's body that is not in a function or class nested
    in it."""
    waiting: list[ast.AST] = list(scope.body)
    while waiting:
        node = waiting.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            waiting.extend(ast.iter_child_nodes(node))


def _bindings(scope: FunctionNode | ast.Module) -> dict[str, list[ast.expr | None]]:
    """What a scope binds each name to, one entry a binding: the value of a
    plain assignment or of a ``with``, ``None`` for any other form. A name
    declared with a type alone is not bound."""
    nodes = list(own_nodes(scope))
    known: dict[ast.AST, ast.expr] = {}
    declared: set[ast.AST] = set()
    for node in nodes:
        if isinstance(node, ast.Assign):
            known.update((target, node.value) for target in node.targets)
        elif isinstance(node, ast.AnnAssign):
            if node.value is None:
                declared.add(node.target)
            else:
                known[node.target] = node.value
        elif isinstance(node, ast.withitem) and node.optional_vars is not None:
            known[node.optional_vars] = node.context_expr
    bound: dict[str, list[ast.expr | None]] = {}
    for node in nodes:
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load) and node not in declared:
            bound.setdefault(node.id, []).append(known.get(node))
    return bound


def values_bound_to(name: str, function: FunctionNode) -> list[ast.expr | None]:
    """What the function binds ``name`` to, one entry a binding (``_bindings``)."""
    return _bindings(function).get(name, [])


def parse_client_source(path: Path) -> ClientSource | None:
    """The file's :class:`ClientSource`; ``None`` when it cannot be read or parsed."""
    try:
        data = read_source_bytes(path)
        with warnings.catch_warnings():
            # The scanned code's own, not this tool's: an invalid escape is a
            # SyntaxWarning from Python 3.12 and a DeprecationWarning before.
            warnings.simplefilter("ignore")
            tree = ast.parse(data)
    except (OSError, SyntaxError, ValueError):
        return None
    source = ClientSource(ConstantResolver(data.decode("utf-8", "ignore"), "python"))
    nodes = list(ast.walk(tree))
    source.module_values = _bindings(tree)
    source.classes = [
        (node.lineno, node.end_lineno or 0) for node in nodes if isinstance(node, ast.ClassDef)]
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
        elif isinstance(node, ast.Global):
            for name in node.names:
                source.module_values.setdefault(name, []).append(None)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    if transport := source.transport(node.value):
                        source.transports[target.id] = transport
                elif isinstance(target, ast.Attribute):
                    source.member_values.append((target, node.value))
                    if target.attr == "base_url":
                        source.rebased.append((target.lineno, ast.unparse(target.value)))
                    elif isinstance(target.value, ast.Name) and target.value.id == "self":
                        source.field_values.setdefault(
                            (source.class_at(target.lineno), target.attr), []).append(node.value)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            called = node.func
            source.calls[
                (called.end_lineno or 0, (called.end_col_offset or 0) - len(called.attr.encode()))
            ] = (node, called.value)
    source.httpx_clients = [
        source.runs_an_app(node) for node in nodes
        if isinstance(node, ast.Call) and source.dotted(node.func) in HTTPX_TYPES
    ]
    return source
