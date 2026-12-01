# SPDX-License-Identifier: AGPL-3.0-or-later
"""``resolved_by`` on Scheme's call edges (audit 0030, WI-hirol).

A call to a name one file defines is ``name``; one the caller's own file
defines among others is ``same_file``; a name no file defines, or one two
other files define, is the unresolved stand-in and carries no mark.
"""
from pathlib import Path

from hypergumbo_lang_common.scheme import analyze_scheme


def test_table_hit_is_name_and_miss_is_unmarked(tmp_path: Path) -> None:
    (tmp_path / "utils.scm").write_text("(define (helper x) x)\n")
    (tmp_path / "main.scm").write_text("(define (run) (helper 1) (missing-fn 2))\n")
    calls = [e for e in analyze_scheme(tmp_path).edges if e.edge_type == "calls"]
    resolved = [e for e in calls if ":helper:" in e.dst]
    external = [e for e in calls if ":missing-fn:" in e.dst]
    assert len(resolved) == 1 and len(external) == 1
    assert resolved[0].resolved_by == "name"
    assert external[0].resolved_by is None


def _calls(root: Path, files: dict[str, str]) -> list:
    for rel, text in files.items():
        (root / rel).write_text(text)
    return [e for e in analyze_scheme(root).edges if e.edge_type == "calls"]


def test_two_files_defining_the_name_leave_the_call_unresolved(tmp_path: Path) -> None:
    """Nothing chooses between two definitions: no pick by read order (ADR-0064)."""
    (edge,) = _calls(tmp_path, {
        "a.scm": "(define (helper x) 1)\n",
        "b.scm": "(define (helper x) 2)\n",
        "main.scm": "(define (run) (helper 1))\n",
    })
    assert edge.is_resolved is False
    assert edge.resolved_by is None
    assert "a.scm" not in edge.dst and "b.scm" not in edge.dst


def test_the_callers_own_definition_is_bound_same_file(tmp_path: Path) -> None:
    (edge,) = _calls(tmp_path, {
        "b.scm": "(define (helper x) 2)\n",
        "main.scm": "(define (helper x) 1)\n(define (run) (helper 1))\n",
    })
    assert edge.is_resolved is True
    assert edge.dst.startswith("scheme:main.scm:")
    assert edge.resolved_by == "same_file"
