# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Robot Framework analyzer's own loop shares both passes among forked
workers and gives the serial output: a file's keywords, suites, resources
and definitions reach the run's tables from wherever it was read, and a file
whose walk raises part-way keeps what it made before the error."""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_common.robot import RobotAnalyzer, _RobotExtractor

FILES = {
    "resources/common.resource": "*** Keywords ***\nOpen App\n    Log    opening\n\n"
                                 "Close App\n    Log    closing\n",
    "resources/extra.resource": "*** Settings ***\nResource    common.resource\n\n"
                                "*** Keywords ***\nRestart App\n    Close App\n    Open App\n",
    "tests/login.robot": "*** Settings ***\nResource    ../resources/extra.resource\n"
                         "Library    SeleniumLibrary\n\n*** Variables ***\n${URL}    http://x\n\n"
                         "*** Test Cases ***\nLogin Works\n    Open App\n    Restart App\n"
                         "    Missing Keyword\n",
    "tests/broken.robot": "*** Settings ***\nResource    ../resources/common.resource\n\n"
                          "*** Keywords ***\nLocal One\n    Open App\n\nLocal Two\n    Close App\n\n"
                          "*** Test Cases ***\nBroken Case\n    Local One\n    Local Two\n",
}


def _repo(tmp_path: Path) -> Path:
    for rel, text in FILES.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return tmp_path


def test_forked_passes_give_the_serial_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _repo(tmp_path)
    real_keyword, real_call = _RobotExtractor._extract_keyword, _RobotExtractor._extract_keyword_call

    def extract_keyword(self, node, path):
        real_keyword(self, node, path)
        if path.name == "broken.robot" and len(self._keywords.get("tests/broken.robot", {})) == 2:
            raise RuntimeError("broken symbols")

    def extract_keyword_call(self, node, path):
        real_call(self, node, path)
        if path.name == "broken.robot":
            raise RuntimeError("broken edges")

    monkeypatch.setattr(_RobotExtractor, "_extract_keyword", extract_keyword)
    monkeypatch.setattr(_RobotExtractor, "_extract_keyword_call", extract_keyword_call)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    result = RobotAnalyzer().analyze(repo)
    serial = output_of(result)
    assert serial["edges"]
    assert [f["path"] for f in result.run.failed_files] == ["tests/broken.robot"] * 2
    assert result.run.files_analyzed == 3
    # The keywords read before the error are kept, and its first call.
    assert {s.name for s in result.symbols} >= {"Local One", "Local Two"}
    assert sum(e.src.startswith("robot:tests/broken.robot") for e in result.edges
               if e.edge_type == "calls") == 1
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        forked = RobotAnalyzer().analyze(repo)
        assert output_of(forked) == serial
        assert forked.run.files_analyzed == 3
