# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/js_ts.py
"""A fastify route registered with ``{ websocket: true }`` records its
transport (WI-rikum part 1).

``fastify.get('/ws', { websocket: true }, handler)`` is the
``@fastify/websocket`` form: the connection is a WebSocket upgrade of a GET.
It was an ``http_route`` GET entry like any other. The route now carries
``route_protocol: websocket`` in meta (the registered key ``routes.route_of``
reads, INV-tibap) and its method stays ``GET``: the marker is still named
``GET /ws`` and its stable id, and the inline handler's, are what they were
(owner ruling 2026-11-29: meta, no bump).
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.analyze.base import make_route_stable_id
from hypergumbo_core.ir import Symbol
from hypergumbo_lang_mainstream.js_ts import analyze_javascript

SERVER = (
    "const fastify = require('fastify')()\n"
    "fastify.register(require('@fastify/websocket'))\n"
    "fastify.get('/ws', { websocket: true }, (socket, req) => {\n"
    "  socket.on('message', m => socket.send('hi'))\n"
    "})\n"
    "fastify.get('/plain', async (req, reply) => { return { ok: true } })\n"
    "fastify.get('/off', { websocket: false }, (socket, req) => {})\n"
    "fastify.get('/short', { websocket, ...opts }, (socket, req) => {})\n"
    "fastify.get('/ext', { 'websocket': true }, wsHandler)\n"
    "fastify.get('/ext2', wsHandler)\n"
)


def _symbols(tmp_path: Path) -> list[Symbol]:
    root = tmp_path / "r"
    root.mkdir()
    (root / "server.js").write_text(SERVER)
    return analyze_javascript(root).symbols


def _route_meta(symbols: list[Symbol], path: str) -> list[dict]:
    """The meta of every symbol that records route ``path``."""
    return [dict(s.meta) for s in symbols if (s.meta or {}).get("route_path") == path]


def test_inline_websocket_handler_records_its_transport(tmp_path: Path) -> None:
    symbols = _symbols(tmp_path)
    handlers = [s for s in symbols if s.name == "_GET_ws_handler"]
    assert len(handlers) == 1  # reach
    meta = handlers[0].meta or {}
    assert meta.get("route_protocol") == "websocket"
    assert meta.get("http_method") == "GET"
    # the id is the GET route's, as it was
    assert handlers[0].stable_id == make_route_stable_id("GET", "/ws")
    # controls: a plain route, ``websocket: false`` and a shorthand or spread
    # option (whose value is not written here) record no transport
    for path in ("/plain", "/off", "/short"):
        found = _route_meta(symbols, path)
        assert found and all("route_protocol" not in m for m in found), (path, found)


def test_external_websocket_handler_marker_records_its_transport(tmp_path: Path) -> None:
    symbols = _symbols(tmp_path)
    markers = [s for s in symbols if s.name == "GET /ext"]
    assert len(markers) == 1  # reach
    assert (markers[0].meta or {}).get("route_protocol") == "websocket"
    assert (markers[0].meta or {}).get("http_method") == "GET"
    assert markers[0].stable_id == make_route_stable_id("GET", "/ext")
    control = [s for s in symbols if s.name == "GET /ext2"]
    assert len(control) == 1 and "route_protocol" not in (control[0].meta or {})
