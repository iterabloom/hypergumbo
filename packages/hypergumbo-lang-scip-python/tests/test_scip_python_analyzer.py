# SPDX-License-Identifier: AGPL-3.0-or-later
"""The registered ``scip_python`` analyzer: its registration and what it hands to the indexer.

How a run ends is every backend's: core's ``test_backend_runner``.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.analyze.registry import (
    SPAN_ROLE_TOKEN,
    MergeAnchor,
    ensure_discovered,
    get_analyzer,
    incumbent_first,
    merge_participants,
)
from hypergumbo_core.backend_runner import run_backend
from hypergumbo_lang_scip_python import analyzer

from recorded_scip_python_0_6_6 import sample_project_index_bytes


class TestRegistration:
    def test_it_is_a_second_non_executing_backend_for_python(self) -> None:
        ensure_discovered()
        a = get_analyzer("scip_python")
        assert a is not None
        assert (a.backend, a.languages, a.executes_analysed_code, a.priority) == ("scip", ["python"], False, 45)
        assert isinstance(a.merge, MergeAnchor) and a.merge.span_role == SPAN_ROLE_TOKEN
        assert a.merge.name_key("Shape.area") == "Shape.area"  # as emitted

    def test_the_syntax_arm_is_the_incumbent(self) -> None:
        ensure_discovered()
        assert [a.name for a in incumbent_first(merge_participants("python"))] == ["python", "scip_python"]


def test_the_indexer_is_given_the_scratch_directory_and_the_repository_s_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict = {}

    def index(project: Path, *, cwd: Path, project_name: str) -> bytes:
        seen.update(project=project, name=project_name, there=cwd.is_dir())
        return sample_project_index_bytes()

    monkeypatch.setattr(analyzer, "run_scip_python_index", index)
    result = run_backend(analyzer.ARM, tmp_path, gate=lambda _name, _root: True, log=lambda _m: None)
    assert seen == {"project": tmp_path, "name": tmp_path.name, "there": True}
    assert result.symbols and result.edges
