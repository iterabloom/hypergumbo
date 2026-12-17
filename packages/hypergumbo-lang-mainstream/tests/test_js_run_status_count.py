# SPDX-License-Identifier: AGPL-3.0-or-later
"""The JavaScript analyzer's three passes are counted for the run's heartbeat.

It has its own file loops, and on a front-end tree it is the longest part of a
run, so each pass opens a stage with its own total: one total for all three
would stand at 100% while two thirds of the work was still to come.
"""
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/js_ts.py
from __future__ import annotations

import io
from pathlib import Path

import pytest

from hypergumbo_core import run_status
from hypergumbo_lang_mainstream.js_ts import analyze_javascript


def test_each_pass_counts_its_files_and_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "a.js").write_text("function f() { return 1; }\n")
    (tmp_path / "b.js").write_text("const { f } = require('./a'); f();\n")
    (tmp_path / "video.ts").write_bytes(b"G\x00\x01")  # not source: in the first total only
    monkeypatch.setenv("HG_HEARTBEAT", "0")
    status = run_status.RunStatus(io.StringIO())
    monkeypatch.setattr(run_status, "STATUS", status)
    opened = []
    open_stage = status.open_stage
    monkeypatch.setattr(status, "open_stage", lambda *a, **k: opened.append(open_stage(*a, **k)) or opened[-1])
    status.begin(True)
    status.phase("Running analyzers")
    analyze_javascript(tmp_path)
    source = sum(p.stat().st_size for p in tmp_path.glob("*.js"))
    assert [(c.stage, c.done, c.expected, c.bytes_done, c.bytes_total) for c in opened] == [
        ("pass 1/3 parse", 3, 3, source + 3, source + 3),
        ("pass 2/3 edges", 2, 2, source, source),
        ("pass 3/3 usages", 2, 2, source, source),
    ]
    assert opened[-1].ended
    status.end(True)
