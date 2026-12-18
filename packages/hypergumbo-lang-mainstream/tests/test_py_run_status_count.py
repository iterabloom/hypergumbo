# SPDX-License-Identifier: AGPL-3.0-or-later
"""The python analyzer's first pass is counted for the run status's heartbeat.

The python analyzer has its own file loop and reads each file inside a helper,
so nothing shared counts it: without its own stage a long python pass shows on
the heartbeat as a stack with no count. Its first pass (parse and symbols) opens
a stage with the files' total and their bytes; the passes after it are not
counted, and the heartbeat says so once the stage has ended.
"""
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/py.py
from __future__ import annotations

import io
from pathlib import Path

import pytest

from hypergumbo_core import run_status
from hypergumbo_lang_mainstream.py import analyze_python


def test_first_pass_counts_files_and_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "a.py").write_text("def f():\n    return 1\n")
    (tmp_path / "b.py").write_text("def g(:\n")  # does not parse: still counted
    monkeypatch.setenv("HG_HEARTBEAT", "0")
    status = run_status.RunStatus(io.StringIO())
    monkeypatch.setattr(run_status, "STATUS", status)
    status.begin(True)
    status.phase("Running analyzers")
    analyze_python(tmp_path)
    (count,) = status._counts.values()
    size = sum(p.stat().st_size for p in tmp_path.glob("*.py"))
    assert (count.stage, count.expected, count.done, count.bytes_total, count.bytes_done,
            count.ended) == ("pass 1 parse", 2, 2, size, size, True)
    assert count.progress_text(0.0, False) == "after pass 1 parse: not counted"
    status.end(True)
