# SPDX-License-Identifier: AGPL-3.0-or-later
"""The registered ``scip_go`` analyzer: registration, what it indexes, skips, success."""
from __future__ import annotations

from pathlib import Path
from typing import Any, List, Optional

import pytest
from google.protobuf.message import DecodeError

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
from hypergumbo_core.pass_silence import (
    BACKEND_DISABLED,
    DEPENDENCY_UNAVAILABLE,
    NO_CANDIDATE_FILES,
    PASS_CRASHED,
    UNREPORTED,
)
from hypergumbo_lang_scip_go.analyzer import (
    analyze_go_with_scip,
    analyze_go_with_scip_impl,
    source_reader,
)
from hypergumbo_lang_scip_go.invoke import ScipGoNotInstalled, ScipGoRefused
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


def _yes(**_: Any) -> bool:
    return True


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


class TestTheSourceReader:
    def test_it_reads_a_file_of_the_repository(self, tmp_path: Path) -> None:
        repo = _write(tmp_path / "repo", {"a/b.go": "package a\n"})
        assert source_reader(repo)("a/b.go") == b"package a\n"

    def test_a_missing_file_and_a_directory_are_none(self, tmp_path: Path) -> None:
        repo = _write(tmp_path / "repo", {"a/b.go": "package a\n"})
        assert source_reader(repo)("a/missing.go") is None
        assert source_reader(repo)("a") is None

    def test_a_path_that_leaves_the_repository_is_none(self, tmp_path: Path) -> None:
        repo = _write(tmp_path / "repo", {"a.go": "package a\n"})
        (tmp_path / "secret.txt").write_text("s")
        assert source_reader(repo)("../secret.txt") is None
        assert source_reader(repo)(str(tmp_path / "secret.txt")) is None

    def test_a_link_out_of_the_repository_is_none(self, tmp_path: Path) -> None:
        repo = _write(tmp_path / "repo", {"a.go": "package a\n"})
        (tmp_path / "secret.txt").write_text("s")
        (repo / "link.go").symlink_to(tmp_path / "secret.txt")
        assert source_reader(repo)("link.go") is None


class TestWhenItDoesNotRun:
    def test_a_gate_that_says_no_is_backend_disabled(self, tmp_path: Path) -> None:
        result = analyze_go_with_scip_impl(tmp_path, gate=lambda **_: False)
        assert result.skipped and result.skip_reason_code == BACKEND_DISABLED
        assert result.skip_reason == "scip-go backend not enabled"

    def test_the_default_gate_says_whether_it_is_off_or_not_there(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import hypergumbo_lang_scip_go.analyzer as analyzer_mod

        monkeypatch.setenv("HYPERGUMBO_SCIP_GO", "0")
        off = analyze_go_with_scip(tmp_path)
        assert (off.skipped, off.skip_reason, off.skip_reason_code) == (
            True, "scip-go backend not enabled", BACKEND_DISABLED)

        monkeypatch.setenv("HYPERGUMBO_SCIP_GO", "1")
        monkeypatch.setattr(analyzer_mod, "should_use_scip_go_backend", lambda **_: False)
        monkeypatch.setattr(analyzer_mod, "scip_go_unavailable_reason", lambda **_: "'scip-go' is not on PATH")
        missing = analyze_go_with_scip_impl(tmp_path)
        assert missing.skip_reason == "scip-go backend on but not available: 'scip-go' is not on PATH"
        assert missing.skip_reason_code == BACKEND_DISABLED

        monkeypatch.setattr(analyzer_mod, "scip_go_unavailable_reason", lambda **_: None)
        vanished = analyze_go_with_scip_impl(tmp_path)
        assert vanished.skip_reason == "scip-go backend on but not available: the probe did not answer"

    @pytest.mark.parametrize("error, steps", [
        (ScipGoNotInstalled("'scip-go' is not on PATH"), True),
        (ScipGoRefused("'go' resolves inside the analysed repository (/r/go)"), False),
    ])
    def test_a_program_gone_at_the_launch_is_dependency_unavailable(
        self, tmp_path: Path, error: Exception, steps: bool,
    ) -> None:
        repo = _write(tmp_path / "repo", {"go.mod": "module example.com/m\n", "a.go": "package a\n"})
        warned: List[str] = []

        def index(*args: Any, **kwargs: Any) -> bytes:
            raise error

        result = analyze_go_with_scip_impl(repo, gate=_yes, index=index, log=warned.append)
        assert result.skipped and result.skip_reason_code == DEPENDENCY_UNAVAILABLE
        assert result.skip_reason == f"scip-go backend: {error}"
        assert len(warned) == 1 and warned[0].startswith(f"scip-go backend did not run on {repo}: ")
        assert ("hypergumbo install-backend scip-go" in warned[0]) is steps

    def test_an_index_that_does_not_parse_is_a_crash(self, tmp_path: Path) -> None:
        repo = _write(tmp_path / "repo", {"go.mod": "module example.com/m\n", "a.go": "package a\n"})

        def translate(*args: Any, **kwargs: Any) -> Any:
            raise DecodeError("truncated")

        result = analyze_go_with_scip_impl(repo, gate=_yes, index=lambda *a, **k: b"\xff", translate=translate,
                                           log=lambda m: None)
        assert result.skipped and result.skip_reason_code == PASS_CRASHED


class TestWhatItIndexes:
    def test_a_tree_with_no_go_at_all_has_no_candidate_files(self, tmp_path: Path) -> None:
        repo = _write(tmp_path / "repo", {"README.md": "x\n"})
        result = analyze_go_with_scip_impl(repo, gate=_yes, index=lambda *a, **k: pytest.fail("ran"))
        assert not result.skipped and result.run is not None
        assert result.run.silence_reason == NO_CANDIDATE_FILES and result.run.warnings == []
        assert (result.symbols, result.edges) == ([], [])

    def test_go_files_outside_any_module_are_recorded_and_warn_nobody(self, tmp_path: Path) -> None:
        repo = _write(tmp_path / "repo", {"scripts/gen.go": "package main\n"})
        warned: List[str] = []
        result = analyze_go_with_scip_impl(repo, gate=_yes, log=warned.append,
                                           index=lambda *a, **k: pytest.fail("ran"))
        assert result.run is not None and result.run.silence_reason == UNREPORTED
        assert warned == []
        assert result.run.warnings == [
            f"UserWarning: scip-go backend indexed nothing in {repo}: it holds Go files and no go.mod"]

    def test_every_module_is_handed_to_the_indexer_and_the_source_to_the_translation(self, tmp_path: Path) -> None:
        seen: dict = {}

        def index(repo_root: Path, modules: List[ModuleDir], *, cwd: Path, log: Any) -> bytes:
            seen["modules"] = [module.relative for module in modules]
            seen["scratch_exists"] = cwd.is_dir()
            seen["scratch"] = cwd
            return _joined()

        result = analyze_go_with_scip_impl(sample_module_root(), gate=_yes, index=index, log=lambda m: None)
        assert seen["modules"] == ["", "tools"] and seen["scratch_exists"]
        assert not seen["scratch"].exists()  # the scratch directory is gone after the run
        assert not result.skipped and result.run is not None and result.run.pass_id == "scip_go"
        assert len(result.symbols) == 21
        # The source was read: the call of an outside interface's method is there.
        assert any(edge.dst == "go:io.Writer:0-0:Write:unresolved" for edge in result.edges)
        assert {symbol.origin_run_id for symbol in result.symbols} == {result.run.execution_id}
        assert result.run.silence_reason is None or result.run.silence_reason != UNREPORTED

    def test_what_the_indexer_logs_is_on_the_run_and_warned(self, tmp_path: Path) -> None:
        warned: List[str] = []

        def index(repo_root: Path, modules: List[ModuleDir], *, cwd: Path, log: Any) -> bytes:
            log("scip-go could not index 1 of 2 module(s) (tools): error: no")
            return place_module(sample_module_index_bytes(), "", SAMPLE_MODULE_PATHS)

        result = analyze_go_with_scip_impl(sample_module_root(), gate=_yes, index=index, log=warned.append)
        assert warned == ["scip-go could not index 1 of 2 module(s) (tools): error: no"]
        assert result.run is not None and result.run.warnings == [f"UserWarning: {warned[0]}"]
        assert len(result.symbols) == 19

    def test_modules_that_gave_no_symbol_while_go_files_are_there_are_unreported(self, tmp_path: Path) -> None:
        warned: List[str] = []
        result = analyze_go_with_scip_impl(sample_module_root(), gate=_yes, index=lambda *a, **k: b"",
                                           log=warned.append)
        assert result.run is not None and result.run.silence_reason == UNREPORTED
        assert len(warned) == 1 and "produced no symbols" in warned[0] and "2 module(s)" in warned[0]

    def test_a_module_with_no_go_file_and_no_symbol_is_not_unreported(self, tmp_path: Path) -> None:
        repo = _write(tmp_path / "repo", {"go.mod": "module example.com/m\n"})
        warned: List[str] = []
        result = analyze_go_with_scip_impl(repo, gate=_yes, index=lambda *a, **k: b"", log=warned.append)
        assert result.run is not None and result.run.silence_reason != UNREPORTED and warned == []

    def test_the_default_warning_is_a_user_warning(self, tmp_path: Path) -> None:
        with pytest.warns(UserWarning, match="produced no symbols"):
            analyze_go_with_scip_impl(sample_module_root(), gate=_yes, index=lambda *a, **k: b"")

    def test_the_modules_can_be_given(self, tmp_path: Path) -> None:
        asked: List[Optional[Path]] = []

        def modules(repo_root: Path) -> List[ModuleDir]:
            asked.append(repo_root)
            return []

        result = analyze_go_with_scip_impl(tmp_path, gate=_yes, modules=modules)
        assert asked == [tmp_path] and result.run is not None
