# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/py.py
"""Two declarations with one name and one kind on one line get two node ids.

A node id is ``language:path:lines:name:kind``, so two same-name same-kind
declarations on one line held ONE id: the validator reported it as held by
two nodes and an edge could not tell them apart (WI-jizus). The analyzers
that can produce such a pair run the shared ``distinguish_same_line_id(s)``
/ ``FileAnalysis.add_symbol`` before any edge reads an id: the first keeps
the plain id, a later twin carries ``@<its start column>`` (ADR-0036 Ruling 1
as amended).

Each test runs the real analyzer, checks reach (two symbols), the ids, each
twin's own edges, and a control with the two declarations on two lines,
whose ids stay plain and whose stable ids equal the twins' (a stable id does
not read the node id).
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.analyze.base import id_with_column
from hypergumbo_lang_mainstream.py import analyze_python


def _pair(symbols, name: str, kind: str, line: int):
    """The two symbols ``name`` / ``kind`` that start on ``line``, by column."""
    found = sorted(
        (s for s in symbols
         if s.name == name and s.kind == kind and s.span.start_line == line),
        key=lambda s: s.span.start_col,
    )
    assert len(found) == 2, [s.id for s in found]  # reach
    first, twin = found
    assert "@" not in first.id.rsplit(":", 2)[1]
    assert twin.id == id_with_column(first.id, twin.span.start_col)
    return first, twin


def _write(root: Path, name: str, text: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text)
    return root


_PY = (
    "def f(): return 1\n"
    "def g(): return 2\n"
    "x = f(); x = g()\n"
    "_, a, _ = (f(), 1, g())\n"
    "class A:\n"
    "    y = f(); y = g()\n"
    "print(x, A.y)\n"
)
_PY_APART = (
    "def f(): return 1\n"
    "def g(): return 2\n"
    "x = f()\n"
    "x = g()\n"
    "_, a, _ = (f(), 1, g())\n"
    "class A:\n"
    "    y = f()\n"
    "    y = g()\n"
    "print(x, A.y)\n"
)


def test_python_same_line_bindings_and_fields_get_two_ids(tmp_path: Path) -> None:
    result = analyze_python(_write(tmp_path / "r", "p.py", _PY))
    x1, x2 = _pair(result.symbols, "x", "variable", 3)
    assert x2.id.endswith(":3-3:x@9:variable")
    u1, u2 = _pair(result.symbols, "_", "variable", 4)
    assert u2.id.endswith(":4-4:_@6:variable")
    y1, y2 = _pair(result.symbols, "A.y", "field", 6)
    assert y2.id.endswith(":6-6:A.y@13:field")
    ids = [s.id for s in result.symbols]
    assert len(ids) == len(set(ids))
    # ``a`` has no twin: plain.
    assert [s.id.rsplit(":", 2)[1] for s in result.symbols if s.name == "a"] == ["a"]
    # The read of ``x`` resolves to the live (later) binding, by its own id.
    refs = [e for e in result.edges if e.edge_type == "references" and ":x" in e.dst]
    assert [e.dst for e in refs] == [x2.id]


def test_python_bindings_on_two_lines_are_unchanged(tmp_path: Path) -> None:
    one = analyze_python(_write(tmp_path / "one", "p.py", _PY))
    apart = analyze_python(_write(tmp_path / "apart", "p.py", _PY_APART))
    xs = [s for s in apart.symbols if s.name == "x"]
    assert [s.id.rsplit(":", 3)[1:] for s in xs] == [["3-3", "x", "variable"], ["4-4", "x", "variable"]]
    ys = [s for s in apart.symbols if s.name == "A.y"]
    assert [s.id.rsplit(":", 2)[1] for s in ys] == ["A.y", "A.y"]
    # Same declarations, one line or two: the same stable ids, in order.
    for name in ("x", "_", "A.y"):
        assert [s.stable_id for s in one.symbols if s.name == name] == [
            s.stable_id for s in apart.symbols if s.name == name
        ]

