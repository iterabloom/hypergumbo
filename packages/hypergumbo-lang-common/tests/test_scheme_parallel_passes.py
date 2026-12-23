# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Scheme analyzer shares both passes' files among forked workers and
gives the serial output: a call resolves against every file's definitions,
a file whose reading raises midway keeps what it had found, and every
file's Pass-1 failure is recorded before any file's Pass-2 failure."""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
import hypergumbo_lang_common.scheme as scheme
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_common.scheme import SchemeAnalyzer

FILES = {
    "a.scm": "(define (twice x) (* 2 x))\n(define (run) (helper (twice 1)))\n",
    "b.scm": "(define (helper y) (twice y))\n(define (broken) (run))\n(define (after) 1)\n",
    "c.scm": "(define (main) (run) (helper 2) (missing 3) (boom) (after))\n",
    "d.sld": "(define-library (d)\n  (begin (define (twice z) z)))\n",
}


def test_forked_passes_give_the_serial_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for rel, text in FILES.items():
        (tmp_path / rel).write_text(text)
    real_signature = scheme.lambda_list_signature
    real_call_name = scheme._get_call_name

    def broken_signature(name, params):
        # Pass 1 of b.scm: raises at its second definition, after the first.
        if name == "broken":
            raise RuntimeError("broken definition")
        return real_signature(name, params)

    def broken_call_name(node):
        # Pass 2 of c.scm: raises at its fourth call, after three edges.
        name = real_call_name(node)
        if name == "boom":
            raise RuntimeError("broken call")
        return name

    monkeypatch.setattr(scheme, "lambda_list_signature", broken_signature)
    monkeypatch.setattr(scheme, "_get_call_name", broken_call_name)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    result = SchemeAnalyzer().analyze(tmp_path)
    serial = output_of(result)
    assert [(f["path"], f["reason"].split(":")[1].strip()) for f in result.run.failed_files] == [
        ("b.scm", "symbols"), ("c.scm", "edges"),
    ]
    names = [s.name for s in result.symbols]
    assert "helper" in names and "broken" not in names and "after" not in names
    callees = [e.dst for e in result.edges if e.src.split(":")[1] == "c.scm"]
    assert len(callees) == 3
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        assert output_of(SchemeAnalyzer().analyze(tmp_path)) == serial
