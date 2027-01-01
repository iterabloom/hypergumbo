# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/_registration_sites.py
"""A registration site's node dispatches to the function the call hands over.

The IPC linker mints ``ipc:receive:<channel>`` for ``ipcMain.handle('ch', h)``,
the WebSocket linker ``ws:connection`` for ``io.on('connection', h)``, the event
linker ``event_subscriber:<event>`` for ``bus.on('job:x', h)``. The enclosure
pass gives each a ``dispatches_to`` edge to its handler. For the first two that
is the function a ``callback_argument_reference`` at the site's file and line
points at, preferring the one the framework row stamped with the site's
concept (WI-pahom, WI-movur); for a queue or event subscriber it is the one the
call's handler argument names.

The linkers read files, and their context's symbols and edges stand for the
JS/TS analyzer's output (this package's tests cannot run the analyzer): a
function symbol per handler, and the ``references`` edge the analyzer emits
for a function passed as an argument, at the call's line.
"""
from __future__ import annotations

from pathlib import Path

from typing import Callable

import pytest

from hypergumbo_core.framework_roles import (
    DECLARED,
    INLINE_HANDLER,
    PULL,
    REGISTERED,
    UNRESOLVED,
)
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers._registration_sites import handler_argument
from hypergumbo_core.linkers.event_sourcing import event_sourcing_linker
from hypergumbo_core.linkers.ipc import ipc_linker
from hypergumbo_core.linkers.message_queue import message_queue_linker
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


def _passed(
    src: Symbol, dst: Symbol, line: int, evidence: str = "callback_argument_reference",
) -> Edge:
    return Edge.create(
        src=src.id, dst=dst.id, edge_type="references", line=line,
        origin="javascript", origin_run_id="r", evidence_type=evidence,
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


def _anonymous(path: str, line: int, name: str, column: int) -> Symbol:
    symbol = _function(path, line, name)
    symbol.span = Span(line, line, column, column + 5)
    symbol.meta = {"anonymous": True}
    return symbol


def _edges(ctx: LinkerContext, *linkers: Callable[[LinkerContext], LinkerResult]) -> set[
    tuple[str, str, str]
]:
    """``(source, type, target)`` by name of what the linkers and the pass add."""
    symbols = [s for linker in linkers for s in linker(ctx).symbols]
    edges = _connect_synthetic_to_enclosing(
        ctx, symbols, pass_id="enclosure-test", run_id="r")
    names = {s.id: s.name for s in [*ctx.symbols, *symbols]}
    return {(names[e.src], e.edge_type, names[e.dst]) for e in edges}


class TestEventListeners:
    """A topic's sites become one node, so none has an edge in."""

    SOURCE = (
        "function wire() {\n"                          # 1
        "  bus.on('job:one', onOne);\n"                # 2
        "  bus.on(\n"                                  # 3
        "    'job:late',\n"                            # 4
        "    onLate,\n"                                # 5
        "  );\n"                                       # 6
        "  bus.on('job:unknown', ext.handler);\n"      # 7
        "  bus.on('job:inline', (m) => use(onOne));\n"  # 8
        "  bus.on('job:p', a); bus.on('job:q', b);\n"  # 9
        "  bus.on('job:r', () => a()); bus.on('job:s', () => b());\n"  # 10
        "  bus.on('job:own', this.onOwn);\n"           # 11
        "  bus.on('job:lost', onLost, onOne);\n"       # 12
        "}\n"                                          # 13
    )

    def test_the_edges(self, tmp_path: Path) -> None:
        _write(tmp_path, {"b.js": self.SOURCE})
        wire = _spanning("b.js", 1, 13, "wire")
        one, late = _function("b.js", 20, "onOne"), _function("b.js", 21, "onLate")
        a, b = _function("b.js", 22, "a"), _function("b.js", 23, "b")
        own = _function("b.js", 24, "Panel.onOwn")
        inline, first, second = (
            _anonymous("b.js", line, name, column)
            for line, name, column in (
                (8, "_cb_8", 23), (10, "_cb_r", 18), (10, "_cb_s", 46))
        )
        ctx = LinkerContext(
            repo_root=tmp_path, symbols=[wire, one, late, a, b, own, inline, first, second],
            edges=[
                _passed(wire, one, 2),
                # The analyzer dates the edge from the call's first line.
                _passed(wire, late, 3),
                _passed(wire, inline, 8), _passed(inline, one, 8),
                _passed(wire, a, 9), _passed(wire, b, 9),
                _passed(wire, first, 10), _passed(wire, second, 10),
                _passed(wire, own, 11, "scip_occurrence_ref"),
                _passed(wire, one, 12),
            ],
        )
        assert _edges(ctx, event_sourcing_linker) == {
            ("event_subscriber:job:one", "dispatches_to", "onOne"),
            ("event_subscriber:job:late", "dispatches_to", "onLate"),
            ("event_subscriber:job:inline", "dispatches_to", "_cb_8"),
            # The argument's name says which function serves which event...
            ("event_subscriber:job:p", "dispatches_to", "a"),
            ("event_subscriber:job:q", "dispatches_to", "b"),
            ("event_subscriber:job:own", "dispatches_to", "Panel.onOwn"),
            # ... and its place says which function written there.
            ("event_subscriber:job:r", "dispatches_to", "_cb_r"),
            ("event_subscriber:job:s", "dispatches_to", "_cb_s"),
        }

    def test_a_token_seen_by_a_type_backend_is_no_handler_by_itself(
        self, tmp_path: Path,
    ) -> None:
        """``onOne`` may be called on the line; only ``this.onOne`` cannot be."""
        _write(tmp_path, {"b.js": "bus.on('job:one', onOne);\n"})
        module, one = _function("b.js", 1, "b.js"), _function("b.js", 20, "onOne")
        ctx = LinkerContext(
            repo_root=tmp_path, symbols=[module, one],
            edges=[_passed(module, one, 1, "scip_occurrence_ref")],
        )
        assert _edges(ctx, event_sourcing_linker) == set()

    def test_an_inline_handler_starts_where_the_argument_does(self, tmp_path: Path) -> None:
        """The analyzer dates both callbacks from line 1."""
        _write(tmp_path, {"b.js": "run(() => 1); bus.on('job:one',\n  (m) => m);\n"})
        module = _function("b.js", 1, "b.js")
        other, inline = _anonymous("b.js", 1, "_cb_run", 4), _anonymous("b.js", 2, "_cb_on", 2)
        ctx = LinkerContext(
            repo_root=tmp_path, symbols=[module, other, inline],
            edges=[_passed(module, other, 1), _passed(module, inline, 1)],
        )
        assert _edges(ctx, event_sourcing_linker) == {
            ("event_subscriber:job:one", "dispatches_to", "_cb_on")}

    def test_two_functions_of_the_name_are_no_handler(self, tmp_path: Path) -> None:
        _write(tmp_path, {"b.js": "bus.on('job:one', onOne);\n"})
        module = _function("b.js", 1, "b.js")
        ones = [_function("b.js", line, "onOne") for line in (20, 30)]
        ctx = LinkerContext(
            repo_root=tmp_path, symbols=[module, *ones],
            edges=[_passed(module, one, 1) for one in ones],
        )
        assert _edges(ctx, event_sourcing_linker) == set()

    def test_two_linkers_that_read_one_call_give_it_one_handler(self, tmp_path: Path) -> None:
        """The sites on a line are counted per role: an IPC receive and an
        event subscriber read from one ``on`` are not two calls."""
        _write(tmp_path, {
            "main.js": "const { ipcMain } = require('electron');\n"
                       "ipcMain.on('log:write', (e, m) => {});\n",
            "preload.js": "const { ipcRenderer } = require('electron');\n"
                          "ipcRenderer.send('log:write');\n",
        })
        module, inline = _function("main.js", 1, "main.js"), _anonymous("main.js", 2, "_cb", 24)
        ctx = LinkerContext(
            repo_root=tmp_path, symbols=[module, inline], edges=[_passed(module, inline, 2)],
        )
        dispatches = {e for e in _edges(ctx, event_sourcing_linker, ipc_linker) if e[1] != "uses"}
        assert dispatches == {
            ("event_subscriber:log:write", "dispatches_to", "_cb"),
            ("ipc:receive:log:write", "dispatches_to", "_cb"),
        }


@pytest.mark.parametrize("language, call, expected", [
    ("javascript", "bus.on('x', h)", ("h", 1)),
    ("javascript", "bus.on(\n  'x',\n  h,\n)", ("h", 3)),
    # A bracket or a comma in a string or an earlier argument is no argument.
    ("javascript", "bus.on('a,)', h)", ("h", 1)),
    ("javascript", "bus.on(name(1, 2), h)", ("h", 1)),
    ("typescript", "bus.on('x', this.onData.bind(this))", ("this.onData", 1)),
    ("typescript", "bus.on('x', this.#onData)", ("this.#onData", 1)),
    ("javascript", "bus.on('x', this.a.onData)", None),
    ("javascript", "bus.on('x', svc.handle)", None),
    ("javascript", "bus.on('x', wrap(h))", None),
    ("javascript", "bus.on('x', wrap(() => h()))", None),
    ("javascript", "bus.on('x', (on) ? a : b)", None),
    ("javascript", "bus.on('x')", None),
    ("javascript", "bus.on('x',\n h", None),
    ("javascript", "bus.on('x',\n (h", None),
    ("javascript", "bus.on('x', (m) => {\n  use(m);\n})", (INLINE_HANDLER, 1)),
    ("javascript", "bus.on('x', async m => m)", (INLINE_HANDLER, 1)),
    ("javascript", "bus.on('x',\n  async function (m) {})", (INLINE_HANDLER, 2)),
    ("typescript", "bus.on('x', async (m: M): Promise<void> => {})", (INLINE_HANDLER, 1)),
    # Longer than is read: an inline function is still seen to start.
    ("javascript", "bus.on('x', (m) => {" + "y;" * 3000 + "})", (INLINE_HANDLER, 1)),
    ("javascript", "bus.on('x', h, " + "y" * 3000 + ")", ("h", 1)),
    ("python", "bus.on('x', h)", ("h", 1)),
    ("python", "bus.on('x', self.h)", ("self.h", 1)),
    ("python", "bus.on('x', mod.h)", None),
    ("python", "bus.on('x', lambda m: h(m))", None),
    ("python", "bus.on('x', on_error=log)", None),
    ("python", "bus.on('x', on_error=log, handler=h)", ("h", 1)),
    ("python", "bus.on('x',\n   handler=\n   h)", ("h", 3)),
    ("python", "bus.on('x', h, on_error=log)", ("h", 1)),
    ("python", "bus.on('x', *hs)", None),
    ("python", "bus.on(*args, h)", None),
    ("java", 'bus.on("x", this::h)', ("this::h", 1)),
    ("java", 'bus.on("x", h)', None),
    ("java", 'bus.on("x", m -> { each(this::h); })', None),
    ("go", 'bus.On("x", svc.Handle)', ("svc.Handle", 1)),
    ("go", 'bus.On("x", func(m int) { each(h) })', None),
])
def test_the_handler_a_call_passes(
    language: str, call: str, expected: tuple[str, int] | None,
) -> None:
    found = handler_argument("a\n" + call + "\nb(c, d)\n", 2, 1, language, 1, ("handler",))
    assert (found and (found.written, found.line)) == expected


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
    # A registration that hands over nothing the analyzer resolved, and a site
    # that names no function.
    (_site("m.py", 6, 6, REGISTERED), ("uses", "outer", None)),
    (_site("m.py", 6, 6, UNRESOLVED), ("uses", "outer", None)),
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


@pytest.mark.parametrize("origin", ["message_queue", "event_sourcing"])
@pytest.mark.parametrize("form", [PULL, DECLARED, REGISTERED, UNRESOLVED])
def test_a_node_several_sites_share_has_no_edge_in_from_one(
    tmp_path: Path, origin: str, form: str,
) -> None:
    """The site stands in a file and no handler is known, so it has no edge out
    either; a SEND on the same line keeps its own."""
    module = _spanning("m.py", 1, 50, "m.py", "file")
    receive, send = _site("m.py", 6, 6, form), _site("m.py", 6, 6, form, "event_publisher")
    send.id += ":send"
    for site in (receive, send):
        site.protocol_origin = origin
    ctx = LinkerContext(repo_root=tmp_path, symbols=[module, receive, send], edges=[])
    (edge,) = _connect_synthetic_to_enclosing(
        ctx, [receive, send], pass_id="p", run_id="r")
    assert (edge.src, edge.edge_type, edge.dst) == (module.id, "uses", send.id)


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


class TestCppCallbacks:
    """C++ has no edge of its own for a function passed by name: the analyzer
    says the call ``setCallback(f)`` calls ``f``, and ``&f`` is a pointer."""

    SOURCE = (
        "#include <PubSubClient.h>\n"                                       # 1
        "PubSubClient one(net); PubSubClient two(net);\n"                   # 2
        'void s() { one.subscribe("a/b"); two.subscribe("a/c");\n'          # 3
        "  one.setCallback(got);\n"                                         # 4
        "  two.setCallback(&app::kept); }\n"                                # 5
    )

    def _context(self, tmp_path: Path, language: str) -> LinkerContext:
        _write(tmp_path, {"a.cpp": self.SOURCE})
        setup, got, kept, net = (
            _function("a.cpp", line, name)
            for line, name in ((3, "s"), (10, "got"), (11, "app::kept"), (12, "other")))
        setup.language = language
        return LinkerContext(
            repo_root=tmp_path, symbols=[setup, got, kept, net],
            edges=[
                _passed(setup, got, 4, "ast_call"),
                _passed(setup, net, 4, "ast_call"),
                _passed(setup, kept, 5, "function_pointer"),
            ],
        )

    def test_the_function_the_argument_names(self, tmp_path: Path) -> None:
        found = _edges(self._context(tmp_path, "cpp"), message_queue_linker)
        assert {edge for edge in found if edge[1] == "dispatches_to"} == {
            ("mqtt:subscribe:a/b", "dispatches_to", "got"),
            ("mqtt:subscribe:a/c", "dispatches_to", "app::kept")}

    def test_a_plain_call_of_another_language_hands_nothing_over(self, tmp_path: Path) -> None:
        found = _edges(self._context(tmp_path, "javascript"), message_queue_linker)
        assert not {edge for edge in found if edge[1] == "dispatches_to"}
