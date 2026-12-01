# SPDX-License-Identifier: AGPL-3.0-or-later
"""Elm: a qualified call is bound through its module's file, never to a namesake (WI-gizon).

``StatusUpdates.update x`` inside ``Views.AlertList.Updates.update`` names
``Views.Status.Updates``. The hint handed to the shared lookup is that
module's file path; the module name with dots matched no path, and with the
registry keeping every holder of ``update`` the own-file step then bound the
call to the caller itself (alertmanager's ui, 13 calls).
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_common.elm import analyze_elm

_STATUS = "module Views.Status.Updates exposing (update)\n\nupdate : Int -> Int\nupdate x =\n    x + 1\n"


def _program(root: Path, call: str, imports: str) -> list:
    (root / "Views" / "Status").mkdir(parents=True)
    (root / "Views" / "AlertList").mkdir(parents=True)
    (root / "Views" / "Status" / "Updates.elm").write_text(_STATUS)
    (root / "Views" / "AlertList" / "Updates.elm").write_text(
        f"module Views.AlertList.Updates exposing (update)\n\n{imports}\n\n"
        f"update : Int -> Int\nupdate x =\n    {call} x\n"
    )
    return [e for e in analyze_elm(root).edges if e.edge_type == "calls"]


def test_a_call_through_an_import_alias_reaches_the_named_module(tmp_path: Path) -> None:
    (edge,) = _program(tmp_path, "StatusUpdates.update", "import Views.Status.Updates as StatusUpdates")
    assert "AlertList/Updates.elm" in edge.src
    assert "Views/Status/Updates.elm" in edge.dst
    assert edge.resolved_by == "import"


def test_a_call_written_with_the_full_module_name_reaches_it(tmp_path: Path) -> None:
    (edge,) = _program(tmp_path, "Views.Status.Updates.update", "import Views.Status.Updates")
    assert "Views/Status/Updates.elm" in edge.dst


def test_a_qualifier_naming_no_file_here_is_not_the_callers_own(tmp_path: Path) -> None:
    edges = _program(tmp_path, "Elsewhere.update", "import Elsewhere")
    assert edges and all(e.dst != e.src for e in edges)
    assert all(e.is_resolved is False for e in edges)
