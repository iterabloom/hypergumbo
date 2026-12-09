# SPDX-License-Identifier: AGPL-3.0-or-later
"""Python's web request handlers reach taint as sources (WI-ritog).

Express and Go handlers were seeded by their request parameter (WI-sosov) and
servlets by their accessor rows; python's three common request shapes were
not, so the classic request-to-shell example read ``inconclusive`` on every
python web app and ``violated`` only on Express. Python's frameworks disagree
on where the request IS, so each is seeded by the mechanism its shape allows:

- Flask: ``request`` is the ``flask.request`` global. Its chains carry that
  module slot (WI-gabak), so ordinary caller-seeded rows match: the
  ``flask.request`` value attributes and ``get_json`` / ``get_data`` in the
  python-web-and-orm COMMUNITY overlay. A community row adds the finding and
  never cleans (ADR-0061 ruling 2), so the handler stays in the disclosure.
- Django function views: the request is positional 0 (``def view(request)``).
- ``http.server``: a ``do_GET`` / ``do_POST`` method's own instance IS the
  request (``self.path``, ``self.headers``, ``self.rfile``), positional 0.

The last two are parameter seeds keyed by the FRAMEWORK the handler's route
concept names (``meta.concepts[].framework``), because python's generic
``http_route`` kind covers all three and has no language-wide contract.

Each end-to-end test asserts reach (a ``violated`` verdict naming the sink)
on a request-to-shell handler, and its control asserts that a handler that
never hands request data to the shell is not reported.
"""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path

import pytest

from hypergumbo_core.cfg import DdgEdge
from hypergumbo_core.cli import main
from hypergumbo_core.taint import (
    FRAMEWORK_ROUTE_CONTRACTS,
    GENERIC_ROUTE_CONTRACTS,
    parameter_seeds,
    represented_ingress_callers,
)

_CLAIMS = (
    "claims:\n"
    "  - id: untrusted-input-no-subprocess\n"
    "    text: request data never reaches a subprocess\n"
    "    constraint:\n"
    "      taint_flow:\n"
    "        source_taint: untrusted_input\n"
    "        prohibited_sink_zone: subprocess\n"
)

_FLASK = (
    "import os\n"
    "import subprocess\n"
    "from flask import Flask, request\n"
    "\n"
    "app = Flask(__name__)\n"
    "\n"
    "\n"
    '@app.route("/run")\n'
    "def run_cmd():\n"
    '    c = request.args.get("c")\n'
    "    subprocess.run(c, shell=True)\n"
    '    return "ok"\n'
    "\n"
    "\n"
    '@app.route("/json", methods=["POST"])\n'
    "def run_json():\n"
    "    body = request.get_json()\n"
    '    subprocess.run(body["cmd"], shell=True)\n'
    '    return "ok"\n'
    "\n"
    "\n"
    '@app.route("/raw", methods=["POST"])\n'
    "def run_raw():\n"
    "    raw = request.data\n"
    "    os.system(raw)\n"
    '    return "ok"\n'
)
_FLASK_CONTROL = (
    "import subprocess\n"
    "from flask import Flask, request\n"
    "\n"
    "app = Flask(__name__)\n"
    "\n"
    "\n"
    '@app.route("/echo")\n'
    "def echo():\n"
    '    return request.args.get("q", "")\n'
    "\n"
    "\n"
    '@app.route("/uptime")\n'
    "def uptime():\n"
    '    return subprocess.run(["uptime"], capture_output=True).stdout\n'
)

_DJANGO_VIEWS = (
    "import subprocess\n"
    "from django.http import HttpResponse\n"
    "\n"
    "\n"
    "def run_view(request):\n"
    '    c = request.GET.get("c")\n'
    "    subprocess.run(c, shell=True)\n"
    '    return HttpResponse("ok")\n'
)
_DJANGO_CONTROL_VIEWS = (
    "import subprocess\n"
    "from django.http import HttpResponse\n"
    "\n"
    "\n"
    "def echo_view(request):\n"
    '    return HttpResponse(request.GET.get("q", ""))\n'
    "\n"
    "\n"
    "def uptime_view(_request):\n"
    '    return HttpResponse(subprocess.run(["uptime"], capture_output=True).stdout)\n'
)
_DJANGO_URLS = (
    "from django.urls import path\n"
    "from . import views\n"
    "\n"
    'urlpatterns = [path("run/", views.run_view)]\n'
)
_DJANGO_CONTROL_URLS = (
    "from django.urls import path\n"
    "from . import views\n"
    "\n"
    "urlpatterns = [\n"
    '    path("echo/", views.echo_view),\n'
    '    path("uptime/", views.uptime_view),\n'
    "]\n"
)

_HTTP_SERVER = (
    "import subprocess\n"
    "from http.server import BaseHTTPRequestHandler, HTTPServer\n"
    "\n"
    "\n"
    "class H(BaseHTTPRequestHandler):\n"
    "    def do_GET(self):\n"
    "        subprocess.run(self.path, shell=True)\n"
    "\n"
    "\n"
    'HTTPServer(("", 8000), H).serve_forever()\n'
)
_HTTP_SERVER_CONTROL = (
    "import subprocess\n"
    "from http.server import BaseHTTPRequestHandler, HTTPServer\n"
    "\n"
    "\n"
    "def uptime():\n"
    '    return subprocess.run(["uptime"], capture_output=True).stdout\n'
    "\n"
    "\n"
    "class H(BaseHTTPRequestHandler):\n"
    "    def do_GET(self):\n"
    "        self.send_response(200)\n"
    "        self.end_headers()\n"
    "        self.wfile.write(self.path.encode())\n"
    "\n"
    "\n"
    'HTTPServer(("", 8000), H).serve_forever()\n'
)


def _verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, str], *extra: str,
) -> tuple[int, dict]:
    repo = tmp_path / "repo"
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    claims = tmp_path / "claims.yaml"
    claims.write_text(_CLAIMS)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
        rc = main(["verify-claims", str(repo), "--claims", str(claims), "--format", "json", *extra])
    [verdict] = json.loads(buf.getvalue())["verdicts"]
    return rc, verdict


def _flow_handlers(verdict: dict) -> set[str]:
    return {step for flow in verdict.get("evidence") or [] for step in flow.get("path", [])}


# --- end to end: verify-claims on one small app per framework ----------------


def test_flask_request_reaching_a_shell_is_violated_through_the_community_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    rc, v = _verdict(tmp_path, monkeypatch, {"app.py": _FLASK})
    assert rc == 1 and v["verdict"] == "violated", v["details"]
    handlers = _flow_handlers(v)
    # Three accessor shapes: a method on an attribute chain, a method on the
    # global itself, a bare attribute read.
    for name in ("run_cmd", "run_json", "run_raw"):
        assert any(f":{name}:function" in h for h in handlers), handlers
    assert "confidence: precise" in v["details"], v["details"]


def test_flask_without_the_community_overlay_stays_inconclusive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The rows are the whole mechanism for Flask: without default overlays
    the request global matches nothing and only the disclosure stands."""
    rc, v = _verdict(tmp_path, monkeypatch, {"app.py": _FLASK}, "--no-default-overlays")
    assert v["verdict"] == "inconclusive", v["details"]
    assert "run_cmd" in v["details"], v["details"]


def test_flask_control_without_a_request_to_shell_flow_is_not_violated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    rc, v = _verdict(tmp_path, monkeypatch, {"app.py": _FLASK_CONTROL})
    assert v["verdict"] == "inconclusive", v["details"]
    assert rc != 1
    # Community rows add a finding and never clean (ADR-0061 ruling 2): echo
    # reads the request through them and stays in the disclosure.
    disclosure = v["details"].split("ALSO", 1)[-1]
    assert "no taint source represents" in disclosure, v["details"]
    assert "echo at" in disclosure and "uptime at" in disclosure, v["details"]


def test_django_view_request_reaching_a_shell_is_violated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    rc, v = _verdict(tmp_path, monkeypatch, {
        "app/__init__.py": "", "app/views.py": _DJANGO_VIEWS, "app/urls.py": _DJANGO_URLS,
    })
    assert rc == 1 and v["verdict"] == "violated", v["details"]
    assert any(":run_view:function" in h for h in _flow_handlers(v)), v["evidence"]
    assert "confidence: precise" in v["details"], v["details"]


def test_django_control_views_are_not_violated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    rc, v = _verdict(tmp_path, monkeypatch, {
        "app/__init__.py": "", "app/views.py": _DJANGO_CONTROL_VIEWS,
        "app/urls.py": _DJANGO_CONTROL_URLS,
    })
    assert v["verdict"] == "inconclusive", v["details"]
    assert rc != 1
    # echo_view read its request (seeded, represented); uptime_view never
    # touched it (unseeded, still named).
    disclosure = v["details"].split("ALSO", 1)[-1]
    assert "uptime_view at" in disclosure, v["details"]
    assert "echo_view at" not in disclosure, v["details"]


def test_http_server_handler_path_reaching_a_shell_is_violated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    rc, v = _verdict(tmp_path, monkeypatch, {"srv.py": _HTTP_SERVER})
    assert rc == 1 and v["verdict"] == "violated", v["details"]
    assert any(":H.do_GET:method" in h for h in _flow_handlers(v)), v["evidence"]


def test_http_server_control_is_not_violated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    rc, v = _verdict(tmp_path, monkeypatch, {"srv.py": _HTTP_SERVER_CONTROL})
    assert v["verdict"] == "inconclusive", v["details"]
    assert rc != 1
    # do_GET reads its instance (seeded, represented): no longer named.
    assert "H.do_GET at" not in v["details"], v["details"]


# --- the producer, directly --------------------------------------------------

_DJ = "python:app/views.py:5-8:run_view:function"
_HS = "python:srv.py:6-7:H.do_GET:method"
_FL = "python:app.py:9-12:run_cmd:function"


def _route(framework: str, concept: str = "route") -> dict:
    return {"concepts": [{"concept": concept, "framework": framework}]}


def _edge(sym: str, var: str, def_line: int, use_line: int) -> DdgEdge:
    return DdgEdge(variable=var, def_block="b0", def_line=def_line, use_block="b0",
                   use_line=use_line, symbol_id=sym)


def test_python_route_contracts_are_keyed_by_framework() -> None:
    assert "python" not in GENERIC_ROUTE_CONTRACTS
    assert FRAMEWORK_ROUTE_CONTRACTS["django"] == ("positional", 0)
    assert FRAMEWORK_ROUTE_CONTRACTS["python-http-server"] == ("positional", 0)
    assert "flask" not in FRAMEWORK_ROUTE_CONTRACTS


def test_a_python_route_seeds_by_its_concept_framework() -> None:
    ingress = [
        {"symbol_id": _DJ, "kind": "http_route", "label": "HTTP route /run/"},
        {"symbol_id": _HS, "kind": "http_route", "label": "HTTP handler: H.do_GET"},
        {"symbol_id": _FL, "kind": "http_route", "label": "HTTP route /run"},
    ]
    seeds = parameter_seeds(
        ingress,
        {_DJ: ("request",), _HS: ("self",), _FL: ("item_id",)},
        [_edge(_DJ, "request", 5, 6), _edge(_HS, "self", 6, 7), _edge(_FL, "item_id", 9, 10)],
        {_DJ: _route("django"), _HS: _route("python-http-server", "route_handler"),
         _FL: _route("flask")},
        "python",
    )
    assert [(s.handler, s.parameter, s.source.module) for s in seeds] == [
        (_DJ, "request", "django.http"), (_HS, "self", "http.server"),
    ]
    assert all(s.source.taint_label == "untrusted_input" and not s.source.community for s in seeds)
    assert represented_ingress_callers([], [], frozenset(), "python", parameter_seeds=seeds) == {_DJ, _HS}


def test_a_python_route_with_no_contracted_framework_or_no_use_seeds_nothing() -> None:
    ingress = [{"symbol_id": _DJ, "kind": "http_route", "label": "HTTP route /run/"}]
    # No concept at all (a marker or an older map).
    assert parameter_seeds(ingress, {_DJ: ("request",)}, [_edge(_DJ, "request", 5, 6)], {}, "python") == []
    # A concept with no framework stamp.
    assert parameter_seeds(
        ingress, {_DJ: ("request",)}, [_edge(_DJ, "request", 5, 6)],
        {_DJ: {"concepts": [{"concept": "route"}, "route"]}}, "python",
    ) == []
    # Contracted, but the view never reads its request.
    assert parameter_seeds(ingress, {_DJ: ("request",)}, [], {_DJ: _route("django")}, "python") == []
