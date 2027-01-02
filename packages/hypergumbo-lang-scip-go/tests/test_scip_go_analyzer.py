# SPDX-License-Identifier: AGPL-3.0-or-later
"""The registered ``scip_go`` analyzer: its registration and what it hands to the indexer.

How a run ends is every backend's: core's ``test_backend_runner``.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, List

import pytest

from hypergumbo_core.analyze.base import AnalysisResult
from hypergumbo_core.analyze.registry import (
    SPAN_ROLE_ITEM,
    SPAN_ROLE_TOKEN,
    MergeAnchor,
    backends_starting_programs_in_project,
    config_optin_backends,
    ensure_discovered,
    get_analyzer,
    incumbent_first,
    merge_participants,
)
from hypergumbo_core.backend_runner import run_backend
from hypergumbo_core.pass_silence import NO_CANDIDATE_FILES, UNREPORTED
from hypergumbo_lang_scip_go import analyzer
from hypergumbo_lang_scip_go.modules import ModuleDir, place_module

from recorded_scip_go_0_2_10 import (
    SAMPLE_MODULE_PATHS,
    sample_module_index_bytes,
    sample_module_root,
    sample_tools_index_bytes,
)


def _write(root: Path, files: dict) -> Path:
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _joined() -> bytes:
    return (place_module(sample_module_index_bytes(), "", SAMPLE_MODULE_PATHS)
            + place_module(sample_tools_index_bytes(), "tools", SAMPLE_MODULE_PATHS))


class TestRegistration:
    def test_it_is_a_second_non_executing_backend_for_go(self) -> None:
        ensure_discovered()
        a = get_analyzer("scip_go")
        assert a is not None
        assert (a.backend, a.languages, a.executes_analysed_code, a.priority, a.emits_origin) == (
            "scip", ["go"], False, 45, "scip")
        assert isinstance(a.merge, MergeAnchor) and a.merge.span_role == SPAN_ROLE_TOKEN
        assert a.merge.name_key("Put") == "Put"  # as emitted

    def test_its_switch_is_a_preference_the_analysed_project_may_not_set(self) -> None:
        ensure_discovered()
        assert "scip_go" in config_optin_backends()
        assert "scip_go" in backends_starting_programs_in_project()

    def test_the_syntax_arm_is_the_incumbent_and_declares_how_its_records_pair(self) -> None:
        ensure_discovered()
        assert [a.name for a in incumbent_first(merge_participants("go"))] == ["go", "scip_go"]
        incumbent = get_analyzer("go")
        assert incumbent is not None and isinstance(incumbent.merge, MergeAnchor)
        assert incumbent.backend == "tree-sitter" and incumbent.merge.span_role == SPAN_ROLE_ITEM
        assert incumbent.merge.name_key("Store.Put") == "Put"
        assert incumbent.merge.name_key("main") == "main"


def _run(repo: Path, log: Any) -> AnalysisResult:
    return run_backend(analyzer.ARM, repo, gate=lambda _name, _root: True, log=log)


class TestWhatItIndexes:
    def test_every_module_is_handed_to_the_indexer_and_the_source_to_the_translation(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        seen: dict = {}

        def index(repo_root: Path, modules: List[ModuleDir], *, cwd: Path, log: Any) -> bytes:
            seen.update(modules=[module.relative for module in modules], scratch=cwd, there=cwd.is_dir())
            return _joined()

        monkeypatch.setattr(analyzer, "index_modules", index)
        result = _run(sample_module_root(), lambda _m: None)
        assert seen["modules"] == ["", "tools"] and seen["there"] and not seen["scratch"].exists()
        assert not result.skipped and len(result.symbols) == 21
        # The source was read: the call of an outside interface's method is there.
        assert any(edge.dst == "go:io.Writer:0-0:Write:unresolved" for edge in result.edges)

    @pytest.mark.parametrize("files, reason, recorded", [
        ({"README.md": "x\n"}, NO_CANDIDATE_FILES, []),
        ({"scripts/gen.go": "package main\n"}, UNREPORTED, ["it holds Go files and no go.mod"]),
    ])
    def test_a_tree_with_no_module_warns_nobody_and_starts_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict, reason: str, recorded: List[str],
    ) -> None:
        monkeypatch.setattr(analyzer, "index_modules", lambda *_a, **_k: pytest.fail("ran"))
        warned: List[str] = []
        result = _run(_write(tmp_path / "repo", files), warned.append)
        assert result.run is not None and result.run.silence_reason == reason and warned == []
        assert [line.rpartition(": ")[2] for line in result.run.warnings] == recorded
