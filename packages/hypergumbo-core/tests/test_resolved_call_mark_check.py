# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the run-time check that a resolved call-family edge carries its mark (WI-pitok).

``scripts/check-resolved-by-sites`` reads whether each creation site PASSES
``resolved_by=``; it cannot see a site that passes ``None`` or claims
``is_resolved=False`` for a target finalize then resolves inside the
repository. ``_check_resolved_call_carries_mark`` reads the verdict itself.
The end-to-end tests run a real survey through finalize, so the check is
seen to read the edges that serialize.
"""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.resolved_by import NAME, RESOLVED_BY_VALUES_KEY
from hypergumbo_core.spec_validator import (
    _WIRED_CHECKS,
    _check_resolved_call_carries_mark,
    validate_ir,
)

_CALLER = "python:a.py:1-2:caller:function"
_CALLEE = "python:a.py:4-5:callee:function"


def _sym(sym_id: str) -> Symbol:
    return Symbol(
        id=sym_id, name=sym_id.rsplit(":", 2)[1], kind="function", language="python",
        path="a.py", span=Span(1, 2, 0, 0),
    )


def _edge(edge_type: str = "calls", *, origin: str = "test-pass", line: int = 2,
          **kwargs: object) -> Edge:
    return Edge.create(src=_CALLER, dst=_CALLEE, edge_type=edge_type, line=line,
                       origin=origin, origin_run_id="run-1", **kwargs)


def test_a_resolved_call_with_no_mark_is_an_error() -> None:
    edge = _edge()
    assert edge.is_resolved and edge.resolved_by is None
    (violation,) = _check_resolved_call_carries_mark([edge])
    assert (violation.severity, violation.validator_class) == ("error", "cross_field")
    assert violation.field_name == "Edge.resolved_by"
    assert violation.record_id == edge.id
    assert "test-pass" in (violation.observed or "")
    assert "1 resolved calls edge" in violation.message


def test_one_violation_per_producer_and_edge_type_counting_its_edges() -> None:
    violations = _check_resolved_call_carries_mark([
        _edge(origin="z-pass", line=2), _edge(origin="z-pass", line=3),
        _edge(origin="a-pass", line=2), _edge("instantiates", origin="a-pass", line=4),
    ])
    assert [(v.observed, v.message.split(" resolved")[0]) for v in violations] == [
        ("origin a-pass, edge type calls", "1"),
        ("origin a-pass, edge type instantiates", "1"),
        ("origin z-pass, edge type calls", "2"),
    ]


def test_what_is_not_flagged() -> None:
    marked = _edge(resolved_by=NAME)
    collapsed = _edge(line=3)
    collapsed.meta = {RESOLVED_BY_VALUES_KEY: ["name", "import"]}
    unresolved = _edge(line=4)
    unresolved.is_resolved = False
    other_type = _edge("imports", line=5)
    assert _check_resolved_call_carries_mark([marked, collapsed, unresolved, other_type]) == []


def test_wired_into_validate_ir_and_disclosed() -> None:
    edge = _edge()
    flagged = [v for v in validate_ir([_sym(_CALLER), _sym(_CALLEE)], [edge], [])
               if v.field_name == "Edge.resolved_by"]
    assert [v.record_id for v in flagged] == [edge.id]
    (entry,) = [c for c in _WIRED_CHECKS if c["check"] == "resolved_call_carries_mark"]
    assert entry["validator_class"] == "cross_field"


def _survey(root: Path) -> dict:
    out = root.parent / f"{root.name}.json"
    sink = io.StringIO()
    with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
        run_behavior_map(root, out_path=out, progress=False, enable_handler_slices=False,
                         no_sketch_fan_out=True, include_sketch_precomputed=False)
    return json.loads(out.read_text())


def _mark_violations(behavior_map: dict) -> list[dict]:
    return [v for v in behavior_map["validation_report"]["violations"]
            if v.get("field_name") == "Edge.resolved_by"]


def _program(root: Path) -> Path:
    root.mkdir()
    (root / "util.py").write_text("def helper():\n    return 1\n")
    (root / "main.py").write_text("from util import helper\n\n\ndef run():\n    return helper()\n")
    return root


def test_a_real_survey_has_no_unmarked_resolved_call(tmp_path: Path) -> None:
    behavior_map = _survey(_program(tmp_path / "clean"))
    resolved = [e for e in behavior_map["edges"]
                if e["type"] == "calls" and e.get("is_resolved") is not False]
    assert resolved, "reach: the program must make a resolved call"
    assert _mark_violations(behavior_map) == []


def test_a_producer_that_drops_the_mark_is_reported_in_the_map(tmp_path: Path,
                                                               monkeypatch) -> None:
    """A producer that passes ``resolved_by=None`` for an in-repository target
    passes the static site check (the keyword is there); the map reports it."""
    real_create = Edge.create.__func__  # type: ignore[attr-defined]

    def dropping(cls, *args, **kwargs):  # type: ignore[no-untyped-def]
        if kwargs.get("edge_type") == "calls":
            kwargs["resolved_by"] = None
        return real_create(cls, *args, **kwargs)

    monkeypatch.setattr(Edge, "create", classmethod(dropping))
    behavior_map = _survey(_program(tmp_path / "dropped"))
    violations = _mark_violations(behavior_map)
    assert violations, "the dropped mark must reach validation_report"
    assert all(v["severity"] == "error" for v in violations)
