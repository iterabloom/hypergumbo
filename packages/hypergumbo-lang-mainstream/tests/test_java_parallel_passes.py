# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Java analyzer's own loop shares both passes among forked workers and
gives the serial output; a file's Pass-1 record crosses from a worker without
its tree, which is parsed again where it arrives."""
from __future__ import annotations

import pickle
from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_mainstream.java import JavaTreeSitterAnalyzer, _JavaFileSymbols

FILES = {
    "src/a/Shape.java": "package a;\npublic interface Shape { int area(); }\n",
    "src/a/Square.java": (
        "package a;\nimport java.util.List;\n"
        "public class Square implements Shape {\n"
        "  private final int side;\n  Square(int s) { side = s; }\n"
        "  public int area() { return side * side; }\n}\n"
    ),
    "src/b/Main.java": (
        "package b;\nimport a.Square;\nimport static java.lang.Math.max;\n"
        "public class Main {\n  public static void main(String[] args) {\n"
        "    Square s = new Square(3);\n    System.out.println(max(s.area(), 1));\n  }\n}\n"
    ),
    "src/b/Broken.java": "package b;\nclass Broken { void f( { }\n",
}


def test_forked_passes_give_the_serial_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for rel, text in FILES.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setattr(forked_workers, "stats", {"workers": 0, "failed": 0})
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    serial = output_of(JavaTreeSitterAnalyzer().analyze(tmp_path))
    assert serial["edges"]
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "3")
    assert output_of(JavaTreeSitterAnalyzer().analyze(tmp_path)) == serial
    assert forked_workers.stats == {"workers": 6, "failed": 0}


def test_a_file_record_crosses_without_its_tree() -> None:
    record = _JavaFileSymbols(b"class A {}", {}, {}, [], [], tree=object())
    copy = pickle.loads(pickle.dumps(record))  # noqa: S301 - our own bytes
    assert copy.tree is None and copy.source == b"class A {}"
    assert record.tree is not None
