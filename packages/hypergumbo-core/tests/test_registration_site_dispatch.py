# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/_registration_sites.py
"""A registration site's node dispatches to the function the call hands over.

The IPC linker mints ``ipc:receive:<channel>`` for ``ipcMain.handle('ch', h)``,
the WebSocket linker ``ws:connection`` for ``io.on('connection', h)``, the event
linker ``event_subscriber:<event>`` for ``bus.on('x', h)``. The enclosure pass
gives each a ``dispatches_to`` edge to the function a
``callback_argument_reference`` at the site's file and line points at,
preferring the one the framework row stamped with the site's concept; where no
function is passed on that line, the call's later lines are read. (WI-pahom,
WI-movur)

The linkers read files, and their context's symbols and edges stand for the
JS/TS analyzer's output (this package's tests cannot run the analyzer): a
function symbol per handler, and the ``references`` edge the analyzer emits
for a function passed as an argument, at the call's line.
"""
from __future__ import annotations

from pathlib import Path

from typing import Callable

import pytest

from hypergumbo_core.framework_roles import DECLARED, PULL, REGISTERED
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers._registration_sites import call_end_line
from hypergumbo_core.linkers.event_sourcing import event_sourcing_linker
from hypergumbo_core.linkers.ipc import ipc_linker
from hypergumbo_core.linkers.registry import (
    LinkerContext,
    LinkerResult,
    _connect_synthetic_to_enclosing,
)
from hypergumbo_core.linkers.websocket import websocket_linker


def _function(path: str, line: int, name: str, concept: str | None = None) -> Symbol:
    meta = {"concepts": [{"concept": concept, "framework": "x"}]} if concept else {}
    return Symbol(
        id=f"javascript:{path}:{line}-{line}:{name}:function", name=name, kind="function",
        language="javascript", path=path, span=Span(line, line, 0, 0),
        origin="javascript", origin_run_id="r", meta=meta,
    )


def _passed(src: Symbol, dst: Symbol, line: int) -> Edge:
    return Edge.create(
        src=src.id, dst=dst.id, edge_type="references", line=line,
        origin="javascript", origin_run_id="r",
        evidence_type="callback_argument_reference",
    )


def _linked(
    linker: Callable[[LinkerContext], LinkerResult], ctx: LinkerContext,
) -> LinkerResult:
    """The linker's result with the enclosure pass's edges, as a survey has."""
    result = linker(ctx)
    result.edges = result.edges + _connect_synthetic_to_enclosing(
        ctx, result.symbols, pass_id="enclosure-test", run_id="r",
    )
    return result


def _dispatches(result) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    names = {s.id: s.name for s in result.symbols}
    for edge in result.edges:
        if edge.edge_type == "dispatches_to":
            out.setdefault(names[edge.src], set()).add(edge.dst)
    return out


def _write(tmp_path: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (tmp_path / name).write_text(text)


MAIN = (
    "const { ipcMain } = require('electron');\n"           # 1
    "ipcMain.handle('settings:read', readSettings);\n"     # 2
    "ipcMain.on('log', (e, m) => xs.map(fmt));\n"          # 3
    "ipcMain.on('a', h1); ipcMain.on('b', h2);\n"          # 4
    "ipcMain.on('two', pick(left, right));\n"              # 5
)
PRELOAD = (
    "const { ipcRenderer } = require('electron');\n"
    "ipcRenderer.invoke('settings:read');\n"
    "ipcRenderer.send('log');\n"
    "ipcRenderer.send('a');\n"
    "ipcRenderer.send('b');\n"
    "ipcRenderer.send('two');\n"
)


class TestIpcReceiveSites:
    def _context(self, tmp_path: Path) -> LinkerContext:
        _write(tmp_path, {"main.js": MAIN, "preload.js": PRELOAD})
        module = _function("main.js", 1, "main.js")
        read = _function("main.js", 10, "readSettings")
        log_cb = _function("main.js", 3, "_cb_on", concept="ipc_handler")
        fmt = _function("main.js", 11, "fmt")
        # Both tagged: the row stamped each, yet the line cannot say which
        # function serves which of its two channels.
        h1 = _function("main.js", 12, "h1", concept="ipc_handler")
        h2 = _function("main.js", 13, "h2", concept="ipc_handler")
        left, right = _function("main.js", 14, "left"), _function("main.js", 15, "right")
        symbols = [module, read, log_cb, fmt, h1, h2, left, right]
        edges = [
            _passed(module, read, 2),
            _passed(module, log_cb, 3),
            _passed(log_cb, fmt, 3),       # passed inside the handler's body
            _passed(module, h1, 4),
            _passed(module, h2, 4),
            _passed(module, left, 5),
            _passed(module, right, 5),
            # Another kind of edge at a site's line is not read.
            Edge.create(
                src=module.id, dst=fmt.id, edge_type="calls", line=2,
                origin="javascript", origin_run_id="r",
            ),
        ]
        return LinkerContext(repo_root=tmp_path, symbols=symbols, edges=edges)

    def test_a_receive_site_dispatches_to_its_handler(self, tmp_path: Path) -> None:
        ctx = self._context(tmp_path)
        result = _linked(ipc_linker, ctx)
        dispatch = _dispatches(result)
        assert dispatch["ipc:receive:settings:read"] == {
            "javascript:main.js:10-10:readSettings:function"}
        edge = next(
            e for e in result.edges
            if e.edge_type == "dispatches_to" and e.dst.endswith(":readSettings:function")
        )
        reference = next(e for e in ctx.edges if e.dst == edge.dst)
        assert edge.meta["dispatch_kind"] == "listener"
        assert edge.meta["channel_kind"] == "ipc"
        assert edge.derived_from == [edge.src, edge.dst, reference.id]

    def test_the_tagged_outermost_function_of_a_line(self, tmp_path: Path) -> None:
        dispatch = _dispatches(_linked(ipc_linker, self._context(tmp_path)))
        assert dispatch["ipc:receive:log"] == {"javascript:main.js:3-3:_cb_on:function"}

    def test_an_ambiguous_line_links_nothing(self, tmp_path: Path) -> None:
        dispatch = _dispatches(_linked(ipc_linker, self._context(tmp_path)))
        # Two receive sites on one line, and one site passing two untagged
        # functions: which function serves the channel is not known.
        assert "ipc:receive:a" not in dispatch
        assert "ipc:receive:b" not in dispatch
        assert "ipc:receive:two" not in dispatch


SERVER = (
    "const io = require('socket.io')(3000);\n"                  # 1
    "io.on('connection', onConnection);\n"                      # 2
    "io.of('/admin').on('connection', onAdmin);\n"              # 3
    "process.on('exit', onExit);\n"                             # 4
    "io.on('connection', (s) => { s.on('ping', onPing); });\n"  # 5
)


class TestWebSocketEndpoints:
    def test_a_connection_endpoint_dispatches_to_its_handler(self, tmp_path: Path) -> None:
        _write(tmp_path, {"server.js": SERVER})
        module = _function("server.js", 1, "server.js")
        on_connection = _function("server.js", 10, "onConnection", "websocket_handler")
        on_admin = _function("server.js", 11, "onAdmin", "websocket_handler")
        on_exit = _function("server.js", 12, "onExit")
        # Line 5: the connection callback, and inside it a socket handler;
        # the row stamped both, the endpoint's handler is the outer one.
        outer = _function("server.js", 5, "_cb_on", "websocket_handler")
        on_ping = _function("server.js", 13, "onPing", "websocket_handler")
        ctx = LinkerContext(
            repo_root=tmp_path,
            symbols=[module, on_connection, on_admin, on_exit, outer, on_ping],
            edges=[
                _passed(module, on_connection, 2),
                _passed(module, on_admin, 3),
                _passed(module, on_exit, 4),
                _passed(module, outer, 5),
                _passed(outer, on_ping, 5),
            ],
        )
        result = _linked(websocket_linker, ctx)
        targets = {
            (s.span.start_line, e.dst)
            for e in result.edges if e.edge_type == "dispatches_to"
            for s in result.symbols if s.id == e.src
        }
        assert targets == {(2, on_connection.id), (3, on_admin.id), (5, outer.id)}
        edge = next(e for e in result.edges if e.edge_type == "dispatches_to")
        assert edge.meta["channel_kind"] == "websocket"


def _spanning(path: str, start: int, end: int, name: str, kind: str = "function") -> Symbol:
    symbol = _function(path, start, name)
    symbol.span = Span(start, end, 0, 0)
    symbol.kind = kind
    return symbol


class TestEventListeners:
    """A topic's sites become one node, so a served site has no edge in."""

    SOURCE = (
        "function wire() {\n"                    # 1
        "  bus.on('one', onOne);\n"               # 2
        "  bus.on(\n"                             # 3
        "    'late',\n"                           # 4
        "    onLate,\n"                           # 5
        "  );\n"                                  # 6
        "  bus.on('unknown', ext.handler);\n"     # 7
        "}\n"                                     # 8
    )

    def _edges(self, tmp_path: Path) -> set[tuple[str, str, str]]:
        _write(tmp_path, {"b.js": self.SOURCE})
        wire = _spanning("b.js", 1, 8, "wire")
        one, late = _function("b.js", 20, "onOne"), _function("b.js", 21, "onLate")
        ctx = LinkerContext(
            repo_root=tmp_path, symbols=[wire, one, late],
            edges=[_passed(wire, one, 2), _passed(wire, late, 5)],
        )
        result = _linked(event_sourcing_linker, ctx)
        names = {s.id: s.name for s in [*ctx.symbols, *result.symbols]}
        return {(names[e.src], e.edge_type, names[e.dst]) for e in result.edges}

    def test_the_edges(self, tmp_path: Path) -> None:
        assert self._edges(tmp_path) == {
            ("event_subscriber:one", "dispatches_to", "onOne"),
            ("event_subscriber:late", "dispatches_to", "onLate"),
            ("wire", "uses", "event_subscriber:unknown"),
        }


@pytest.mark.parametrize("content, start, end", [
    ("bus.on('x', h)", 0, 1),
    ("a\nbus.on(\n  'x',\n  h,\n)\n", 2, 5),
    # A parenthesis in a string closes nothing.
    ("bus.on(')',\n h)", 0, 2),
    ("bus.on('x',\n h", 0, 1),
    ("bus.on('x',\n" + "y" * 3000 + ")", 0, 1),
    ("bus", 0, 1),
])
def test_the_line_a_call_closes_on(content: str, start: int, end: int) -> None:
    line = content[:start].count("\n") + 1
    assert call_end_line(content, start, line) == end


def _site(path: str, start: int, end: int, form: str, role: str = "event_subscriber") -> Symbol:
    symbol = _spanning(path, start, end, f"site:{start}")
    symbol.language = None
    symbol.meta = {"framework_role": role, "receive_form": form}
    return symbol


@pytest.mark.parametrize("site, expected", [
    # A pull site and a marker inside a function: the function around it.
    (_site("m.py", 6, 6, PULL), ("dispatches_to", "outer", "receiver")),
    (_site("m.py", 6, 6, DECLARED), ("dispatches_to", "outer", "receiver")),
    # A decorator on line 7 of the declaration on line 8.
    (_site("m.py", 7, 8, DECLARED), ("dispatches_to", "inner", "receiver")),
    # The class body and the file serve nothing.
    (_site("m.py", 21, 21, PULL), ("uses", "Klass", None)),
    (_site("m.py", 40, 40, DECLARED), ("uses", "m.py", None)),
    # A registration that hands over nothing the analyzer resolved.
    (_site("m.py", 6, 6, REGISTERED), ("uses", "outer", None)),
])
def test_who_serves_a_site(
    tmp_path: Path, site: Symbol, expected: tuple[str, str, str | None],
) -> None:
    symbols = [
        _spanning("m.py", 1, 50, "m.py", "file"),
        _spanning("m.py", 5, 12, "outer"),
        _spanning("m.py", 8, 10, "inner"),
        _spanning("m.py", 20, 22, "Klass", "class"),
    ]
    ctx = LinkerContext(repo_root=tmp_path, symbols=[*symbols, site], edges=[])
    (edge,) = _connect_synthetic_to_enclosing(ctx, [site], pass_id="p", run_id="r")
    names = {s.id: s.name for s in symbols}
    real = edge.dst if edge.src == site.id else edge.src
    assert (edge.edge_type, names[real], (edge.meta or {}).get("dispatch_kind")) == expected
    assert "channel_kind" not in (edge.meta or {})
    assert edge.derived_from == [edge.src, edge.dst]


def test_the_channel_kind_a_role_implies(tmp_path: Path) -> None:
    poll = _spanning("m.py", 5, 12, "poll")
    site = _site("m.py", 6, 6, PULL, "mq_subscriber")
    ctx = LinkerContext(repo_root=tmp_path, symbols=[poll, site], edges=[])
    (edge,) = _connect_synthetic_to_enclosing(ctx, [site], pass_id="p", run_id="r")
    assert (edge.dst, edge.meta["channel_kind"]) == (poll.id, "queue")


def test_a_starlette_route_is_not_read(tmp_path: Path) -> None:
    """The framework tags the handlers of JS/TS registrations alone."""
    _write(tmp_path, {"app.py": "routes = [WebSocketRoute('/ws', serve)]\n"})
    module = _spanning("app.py", 1, 1, "app.py", "file")
    serve = _function("app.py", 3, "serve")
    reference = Edge.create(
        src=module.id, dst=serve.id, edge_type="references", line=1,
        origin="python", origin_run_id="r", evidence_type="function_reference",
    )
    ctx = LinkerContext(repo_root=tmp_path, symbols=[module, serve], edges=[reference])
    assert _dispatches(_linked(websocket_linker, ctx)) == {}
