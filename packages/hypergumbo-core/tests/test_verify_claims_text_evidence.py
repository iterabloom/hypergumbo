# SPDX-License-Identifier: AGPL-3.0-or-later
"""The text view of a violated taint claim shows the route, and can be brief.

``--format json`` has carried each flow's ``path`` and ``sink_call_sites``
since the evidence rows were added; the text view named only the two ends, so
a reader reviewing a finding could not see which functions carry the value
without switching formats. ``--brief`` exists for the opposite complaint: the
coverage and catalogue notes are the same forty lines on every run.
"""

from __future__ import annotations

from pathlib import Path

from hypergumbo_core.cli import main
from hypergumbo_core.verify_claims import ClaimVerdict, render_evidence_text

_APP = '''\
import os
import subprocess


def main():
    handle(os.environ["TOKEN"])


def handle(value):
    launch(value)


def launch(command):
    subprocess.run(command, shell=True)
'''

_CLAIMS = """\
claims:
  - id: secret-to-subprocess
    text: no secret reaches a subprocess
    constraint:
      taint_flow:
        source_taint: host_secret
        prohibited_sink_zone: subprocess
  - id: secret-to-network
    text: no secret reaches the network
    constraint:
      taint_flow:
        source_taint: host_secret
        prohibited_sink_zone: network
  - id: secret-to-database
    text: no secret reaches a database
    constraint:
      taint_flow:
        source_taint: host_secret
        prohibited_sink_zone: database
"""


def _run(tmp_path: Path, monkeypatch, capsys, *flags: str) -> "tuple[int, str]":
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    (repo / "app.py").write_text(_APP, encoding="utf-8")
    claims = tmp_path / "claims.yaml"
    claims.write_text(_CLAIMS, encoding="utf-8")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    code = main(["verify-claims", str(repo), "--claims", str(claims), *flags])
    return code, capsys.readouterr().out


def _verdict(evidence: list[dict], count: int) -> ClaimVerdict:
    return ClaimVerdict(
        claim_id="c", claim_text="t", verdict="violated",
        evidence_count=count, evidence=evidence,
    )


_ROW = {
    "source_primitives": ["os.environ"],
    "sink_primitives": ["subprocess.run"],
    "source_symbol": "python:app.py:5-6:main:function",
    "sink_symbol": "python:subprocess:0-0:run:external_symbol",
    "path": [
        "python:app.py:5-6:main:function",
        "python:app.py:9-10:handle:function",
        "python:app.py:13-14:launch:function",
    ],
    "sink_call_sites": [[
        "python:app.py:13-14:launch:function",
        "python:subprocess:0-0:run:external_symbol",
    ]],
    "analysis_method": "ddg",
    "confidence": "precise",
}


def test_a_row_shows_its_ends_its_path_and_where_the_sink_is_called() -> None:
    assert render_evidence_text(_verdict([_ROW], 1)) == [
        "    Evidence (1 of 1 flow(s); --format json has every field):",
        "      os.environ -> subprocess.run  [ddg, precise]",
        "        path: main (app.py:5) -> handle (app.py:9) -> launch (app.py:13)",
        "        sink called in: launch (app.py:13)",
    ]


def test_rows_past_the_limit_are_counted_not_listed() -> None:
    lines = render_evidence_text(_verdict([_ROW] * 7, 9), limit=2)
    assert lines[0] == (
        "    Evidence (2 of 9 flow(s); --format json has every field):")
    assert sum("os.environ -> subprocess.run" in line for line in lines) == 2


def test_a_symbol_outside_the_repository_is_named_without_a_line() -> None:
    row = dict(_ROW, path=[
        "python:app.py:5-6:main:function",
        "rust:std::fs:0-0:write:external_symbol",
    ], sink_call_sites=[])
    lines = render_evidence_text(_verdict([row], 1))
    assert lines[2] == "        path: main (app.py:5) -> std::fs.write"
    assert len(lines) == 3


def test_a_verdict_with_no_evidence_prints_nothing() -> None:
    assert render_evidence_text(_verdict([], 0)) == []


def test_the_text_view_prints_the_route(tmp_path, monkeypatch, capsys) -> None:
    code, out = _run(tmp_path, monkeypatch, capsys)
    assert code == 1
    assert "    Evidence (" in out
    assert "path: main (app.py:5) -> handle (app.py:9) -> launch (app.py:13)" in out
    assert "sink called in: launch (app.py:13)" in out
    # The full view keeps every note.
    assert "Data-flow coverage" in out
    assert "NOTE: a catalogue row binds" in out


def test_brief_keeps_verdicts_and_routes_and_drops_the_notes(
    tmp_path, monkeypatch, capsys,
) -> None:
    full_code, full = _run(tmp_path, monkeypatch, capsys)
    code, out = _run(tmp_path, monkeypatch, capsys, "--brief")
    assert code == full_code == 1
    for claim in ("secret-to-subprocess", "secret-to-network", "secret-to-database"):
        assert f"[{claim}]" in out
    assert "path: main (app.py:5)" in out
    assert "Data-flow coverage" not in out
    assert "NOTE: a catalogue row binds" not in out
    assert "--brief left out" in out
    assert len(out.splitlines()) < len(full.splitlines()) / 2


def test_brief_says_a_repeated_caveat_once(tmp_path, monkeypatch, capsys) -> None:
    """Two claims qualified by one launch print the caveat once and point back."""
    _code, full = _run(tmp_path, monkeypatch, capsys)
    _code, out = _run(tmp_path, monkeypatch, capsys, "--brief")
    caveat = "hypergumbo cannot see inside a launched program"
    assert full.count(caveat) == 2
    assert out.count(caveat) == 1
    assert out.count(
        "CAVEAT (opaque_boundary): same as for [secret-to-network].") == 1


def test_brief_says_a_repeated_withholding_reason_once() -> None:
    from hypergumbo_core.verify_claims import render_verdicts_text

    def withheld(claim_id: str, zone: str) -> ClaimVerdict:
        return ClaimVerdict(
            claim_id=claim_id, claim_text="t", verdict="inconclusive",
            details=f"No flow reaches {zone} zone. NOT CONFIRMED: php has no "
                    f"catalogue.")

    verdicts = [withheld("a", "network"), withheld("b", "database")]
    full = render_verdicts_text(verdicts)
    assert sum("php has no catalogue." in line for line in full) == 2
    assert render_verdicts_text(verdicts, brief=True) == [
        "  ? [a] t",
        "    Verdict: inconclusive",
        "    No flow reaches network zone. NOT CONFIRMED: php has no catalogue.",
        "  ? [b] t",
        "    Verdict: inconclusive",
        "    No flow reaches database zone. NOT CONFIRMED: same reason as [a].",
    ]


def test_brief_does_not_change_the_json_view(tmp_path, monkeypatch, capsys) -> None:
    _code, plain = _run(tmp_path, monkeypatch, capsys, "--format", "json")
    _code, brief = _run(tmp_path, monkeypatch, capsys, "--format", "json", "--brief")
    assert plain == brief


def test_an_id_that_does_not_parse_is_printed_whole() -> None:
    row = dict(_ROW, path=["not-a-symbol-id"], sink_call_sites=[])
    assert render_evidence_text(_verdict([row], 1))[2] == (
        "        path: not-a-symbol-id")
