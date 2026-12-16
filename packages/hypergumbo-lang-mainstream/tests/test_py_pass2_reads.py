# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Python second pass's recorded reads (ADR-0068 step 8).

``py.PASS2_TAP``, when set, is called once per file before its second pass
with the tables other files built; a :class:`Recorder` it returns is wrapped
around those tables for that file. Pinned here: recording changes nothing in
the output; each file's recorder holds its reads; and replaying a file's
reads against the next run's tables tells an edit that changes what a file
read (a caller of a renamed function) from one that does not (a file that
never looked at it).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from hypergumbo_core.recorded_reads import Recorder

from hypergumbo_lang_mainstream import py

_FILES = {
    "pkg/__init__.py": "from .core import helper\n",
    "pkg/core.py": "def helper(x):\n    return twice(x)\n\n\ndef twice(v):\n    return v * 2\n",
    "main.py": "from pkg import helper\n\n\ndef run():\n    return helper(1)\n",
    "other.py": "import os\n\n\ndef alone():\n    return os.getcwd()\n",
}


def _tree(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _shape(result: Any) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    return (sorted((s.id, s.kind, tuple(s.modifiers)) for s in result.symbols),
            sorted((e.src, e.dst, e.edge_type, e.line) for e in result.edges))


class _Tap:
    def __init__(self) -> None:
        self.recorders: dict[str, Recorder] = {}
        self.tables: dict[str, dict[str, Any]] = {}

    def __call__(self, py_file: Path, tables: dict[str, Any]) -> Recorder:
        self.recorders[py_file.name] = Recorder()
        self.tables[py_file.name] = tables
        return self.recorders[py_file.name]


def test_recording_changes_nothing_and_holds_each_files_reads(tmp_path: Path, monkeypatch) -> None:
    root = _tree(tmp_path / "repo", _FILES)
    plain = _shape(py.analyze_python(root))
    tap = _Tap()
    monkeypatch.setattr(py, "PASS2_TAP", tap)
    recorded = _shape(py.analyze_python(root))
    assert recorded == plain
    assert set(tap.recorders) == {"__init__.py", "core.py", "main.py", "other.py"}
    assert tap.recorders["main.py"].reads
    assert all(rec.reusable for rec in tap.recorders.values())


def test_replay_finds_the_files_an_edit_reaches(tmp_path: Path, monkeypatch) -> None:
    root = _tree(tmp_path / "repo", _FILES)
    before = _Tap()
    monkeypatch.setattr(py, "PASS2_TAP", before)
    py.analyze_python(root)
    (root / "pkg/core.py").write_text(
        "def helper_renamed(x):\n    return twice(x)\n\n\ndef twice(v):\n    return v * 2\n")
    (root / "pkg/__init__.py").write_text("from .core import helper_renamed as helper\n")
    after = _Tap()
    monkeypatch.setattr(py, "PASS2_TAP", after)
    py.analyze_python(root)
    changed = {name for name, rec in before.recorders.items()
               if rec.replay(after.tables[name])}
    assert "main.py" in changed
    assert "other.py" not in changed


def test_a_tap_that_returns_no_recorder_leaves_the_tables_bare(tmp_path: Path, monkeypatch) -> None:
    root = _tree(tmp_path / "repo", _FILES)
    plain = _shape(py.analyze_python(root))
    seen: list[str] = []

    def skip(py_file: Path, tables: dict[str, Any]) -> None:
        seen.append(py_file.name)

    monkeypatch.setattr(py, "PASS2_TAP", skip)
    assert _shape(py.analyze_python(root)) == plain
    assert "main.py" in seen
