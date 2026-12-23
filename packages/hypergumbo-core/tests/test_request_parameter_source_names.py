# SPDX-License-Identifier: AGPL-3.0-or-later
"""A request handler's request parameter is named as the request (WI-surur).

A starter claim's violated verdict on an ``http.server`` handler named its
source ``http.server.self``: the record spells a parameter seed
``<framework module>.<parameter>``, like a catalogued call, and a reader
cannot tell from that what was read. The finding now carries
``source_parameters`` (which of its source primitives are a handler's
request parameter), the JSON evidence row carries it, and the text view and
the verdict's ``details`` say "the request (handler parameter `self`,
http.server)". The JSON ``source_primitives`` value is unchanged.
"""

from __future__ import annotations

import json

from hypergumbo_core.taint import TaintFlowFinding, collapse_unadjudicated_flows
from hypergumbo_core.verify_claims import source_names

_HANDLER = """\
import subprocess
from http.server import BaseHTTPRequestHandler


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        name = self.rfile.readline().decode()
        run_report(name)


def run_report(name):
    subprocess.run(["report", name])
"""

_CLAIM = """\
claims:
  - id: c1
    text: no request reaches a subprocess
    constraint:
      taint_flow:
        source_taint: untrusted_input
        prohibited_sink_zone: subprocess
"""


def _run(tmp_path, monkeypatch, capsys, *extra: str) -> "tuple[int, str]":
    from hypergumbo_core.cli import main

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text(_HANDLER, encoding="utf-8")
    claims = tmp_path / "claims.yaml"
    claims.write_text(_CLAIM, encoding="utf-8")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    code = main(["verify-claims", str(repo), "--claims", str(claims), *extra])
    return code, capsys.readouterr().out


def test_the_text_view_names_the_request(tmp_path, monkeypatch, capsys) -> None:
    code, out = _run(tmp_path, monkeypatch, capsys)
    assert code == 1
    assert ("the request (handler parameter `self`, http.server) "
            "-> subprocess.run") in out
    assert "http.server.self" not in out


def test_the_json_row_says_which_source_is_the_request(
    tmp_path, monkeypatch, capsys,
) -> None:
    code, out = _run(tmp_path, monkeypatch, capsys, "--json")
    assert code == 1
    (verdict,) = json.loads(out)["verdicts"]
    (row,) = verdict["evidence"]
    assert row["source_primitives"] == ["http.server.self"]
    assert row["source_parameters"] == ["http.server.self"]
    assert "the request (handler parameter `self`, http.server)" in verdict["details"]


def _finding(primitive: str, parameters: "tuple[str, ...]") -> TaintFlowFinding:
    module, name = primitive.rsplit(".", 1)
    return TaintFlowFinding(
        taint_label="untrusted_input", source_symbol="python:a.py:1-2:h:function",
        source_primitive=name, source_module=module,
        sink_symbol="python:subprocess:0-0:run:external_symbol",
        sink_primitive="run", sink_module="subprocess", sink_zone="subprocess",
        sanitized=False, confidence="approximate",
        analysis_method="ddg_mixed", source_parameters=parameters)


def test_a_collapsed_row_keeps_every_request_parameter() -> None:
    (row,) = collapse_unadjudicated_flows([
        _finding("http.server.self", ("http.server.self",)),
        _finding("socket.socket.recv", ()),
    ])
    assert row.source_parameters == ("http.server.self",)
    assert source_names(row.source_primitives, row.source_parameters) == (
        "the request (handler parameter `self`, http.server)",
        "socket.socket.recv",
    )


def test_a_catalogued_call_keeps_its_name() -> None:
    """The control: only a listed parameter is renamed, whatever its spelling."""
    assert source_names(("express.req", "net/http.r"), ("net/http.r",)) == (
        "express.req", "the request (handler parameter `r`, net/http)")
