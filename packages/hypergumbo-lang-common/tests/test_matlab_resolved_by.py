# SPDX-License-Identifier: AGPL-3.0-or-later
"""``resolved_by`` on MATLAB's call edges (audit 0030, WI-hirol).

A call to a name one file declares is ``name``; one the caller's own file
declares among others is ``same_file``; a function no file declares
(``disp``), or one two other files declare, is the unresolved stand-in and
carries no mark.
"""
from pathlib import Path

from hypergumbo_lang_common.matlab import analyze_matlab


def test_table_hit_is_name_and_miss_is_unmarked(tmp_path: Path) -> None:
    (tmp_path / "helper.m").write_text("function y = helper(x)\n    y = x;\nend\n")
    (tmp_path / "main.m").write_text("function run()\n    helper(1);\n    disp(1);\nend\n")
    calls = [e for e in analyze_matlab(tmp_path).edges if e.edge_type == "calls"]
    resolved = [e for e in calls if ":helper:" in e.dst]
    external = [e for e in calls if ":disp:" in e.dst]
    assert len(resolved) == 1 and len(external) == 1
    assert resolved[0].resolved_by == "name"
    assert external[0].resolved_by is None


def _calls(root: Path, files: dict[str, str]) -> list:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    return [e for e in analyze_matlab(root).edges if e.edge_type == "calls"]


def test_two_files_declaring_the_name_leave_the_call_unresolved(tmp_path: Path) -> None:
    """Nothing chooses between two declarations: no pick by read order (ADR-0064)."""
    (edge,) = _calls(tmp_path, {
        "a/helper.m": "function y = helper(x)\n    y = 1;\nend\n",
        "b/helper.m": "function y = helper(x)\n    y = 2;\nend\n",
        "main.m": "function run()\n    helper(1);\nend\n",
    })
    assert edge.is_resolved is False
    assert edge.resolved_by is None
    assert "a/helper.m" not in edge.dst and "b/helper.m" not in edge.dst


def test_the_callers_own_declaration_is_bound_same_file(tmp_path: Path) -> None:
    (edge,) = _calls(tmp_path, {
        "b/helper.m": "function y = helper(x)\n    y = 2;\nend\n",
        "main.m": "function run()\n    helper(1);\nend\n\nfunction y = helper(x)\n    y = 1;\nend\n",
    })
    assert edge.is_resolved is True
    assert edge.dst.startswith("matlab:main.m:")
    assert edge.resolved_by == "same_file"
