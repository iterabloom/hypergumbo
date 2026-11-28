# SPDX-License-Identifier: AGPL-3.0-or-later
"""``resolved_by`` on Robot Framework's call edges (audit 0030, WI-hirol; ADR-0064).

The analyzer binds a keyword invocation on Robot's own rule (the caller's
file, then the namespace of the suite that runs it): a keyword of the
caller's own file is ``same_file``, one reached through ``Resource``
settings ``import``. A library keyword no file defines is an unresolved stub
and carries no mark. (It was ``name``: one run-wide table of every keyword
and test case, the last one registered winning.)
"""
from pathlib import Path

from hypergumbo_lang_common.robot import analyze_robot


def test_own_file_is_same_file_resource_is_import_and_miss_is_unmarked(tmp_path: Path) -> None:
    (tmp_path / "keywords.robot").write_text(
        "*** Keywords ***\nOpen Login Page\n    Open Browser    http://x\n"
    )
    (tmp_path / "suite.robot").write_text(
        "*** Settings ***\nResource    keywords.robot\n\n"
        "*** Test Cases ***\nValid Login\n    Open Login Page\n    Local Step\n\n"
        "*** Keywords ***\nLocal Step\n    No Operation\n"
    )
    calls = [e for e in analyze_robot(tmp_path).edges if e.edge_type == "calls"]
    resolved = [e for e in calls if ":Open Login Page:" in e.dst]
    local = [e for e in calls if ":Local Step:" in e.dst]
    external = [e for e in calls if ":Open Browser:" in e.dst]
    assert len(resolved) == 1 and len(local) == 1 and len(external) == 1
    assert resolved[0].meta["resolved_by"] == "import"
    assert local[0].meta["resolved_by"] == "same_file"
    assert "resolved_by" not in (external[0].meta or {})
