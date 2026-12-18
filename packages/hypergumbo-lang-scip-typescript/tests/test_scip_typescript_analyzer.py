# SPDX-License-Identifier: AGPL-3.0-or-later
"""The registered ``scip_typescript`` analyzer: registration, what it indexes, skips, success."""
from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import Any, List

import pytest
from google.protobuf.message import DecodeError

from hypergumbo_core.analyze.registry import (
    SPAN_ROLE_ITEM,
    SPAN_ROLE_TOKEN,
    MergeAnchor,
    MergeDisjoint,
    ensure_discovered,
    get_analyzer,
    incumbent_first,
    merge_participants,
)
from hypergumbo_core.pass_silence import (
    BACKEND_DISABLED,
    DEPENDENCY_UNAVAILABLE,
    NO_CANDIDATE_CONSTRUCT,
    PASS_CRASHED,
    UNREPORTED,
)
from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_lang_scip_typescript.analyzer import (
    analyze_typescript_with_scip,
    analyze_typescript_with_scip_impl,
    index_repository,
)
from hypergumbo_lang_scip_typescript.invoke import ScipTypescriptNotInstalled, ScipTypescriptRefused

from recorded_scip_typescript_0_4_0 import sample_project_index_bytes

_generated: Any = scip_pb2


def _index_bytes(*paths: str) -> bytes:
    index = _generated.Index()
    for path in paths:
        index.documents.add().relative_path = path
    return index.SerializeToString()


def _touch(path: Path, text: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


class TestRegistration:
    def test_it_is_a_second_non_executing_backend_for_both_languages(self) -> None:
        ensure_discovered()
        a = get_analyzer("scip_typescript")
        assert a is not None
        assert (a.backend, a.languages, a.executes_analysed_code, a.priority, a.emits_origin) == (
            "scip", ["typescript", "javascript"], False, 45, "scip")
        assert isinstance(a.merge, MergeAnchor) and a.merge.span_role == SPAN_ROLE_TOKEN
        assert a.merge.name_key("area") == "area"  # as emitted

    @pytest.mark.parametrize("language", ["typescript", "javascript"])
    def test_the_syntax_arm_is_the_incumbent(self, language: str) -> None:
        ensure_discovered()
        assert [a.name for a in incumbent_first(merge_participants(language))] == [
            "javascript", "scip_typescript"]

    def test_the_syntax_arm_declares_how_its_records_pair(self) -> None:
        ensure_discovered()
        incumbent = get_analyzer("javascript")
        assert incumbent is not None and isinstance(incumbent.merge, MergeAnchor)
        assert incumbent.merge.span_role == SPAN_ROLE_ITEM
        assert incumbent.merge.name_key("Shape.area") == "area"
        assert incumbent.merge.name_key("main") == "main"

    @pytest.mark.parametrize("language", ["vue", "svelte"])
    def test_the_component_languages_have_nothing_to_merge(self, language: str) -> None:
        """The syntax arm also reads component files, and this backend does
        not. The component analyzers declare the disjointness, so the pair is
        declared and no merge runs for those languages."""
        ensure_discovered()
        component = get_analyzer(language)
        assert component is not None and isinstance(component.merge, MergeDisjoint)
        assert "javascript" in component.merge.partners
        assert merge_participants(language) == []


class TestWhatIsIndexed:
    def test_the_repositorys_projects_then_the_files_they_left_out(self, tmp_path: Path) -> None:
        repo, scratch = tmp_path / "repo", tmp_path / "scratch"
        _touch(repo / "tsconfig.json", "{}")
        _touch(repo / "src" / "a.ts")
        _touch(repo / "scripts" / "build.js")
        _touch(repo / "README.md")
        scratch.mkdir()
        calls: List[List[Path]] = []

        def index(repo_root: Path, projects: List[Path], *, cwd: Path, log: Any) -> bytes:
            calls.append(list(projects))
            return _index_bytes("src/a.ts") if len(calls) == 1 else _index_bytes("scripts/build.js")

        data = index_repository(repo, scratch, log=lambda m: None, index=index)
        assert calls == [[repo.resolve()], [scratch / "rest"]]
        config = json.loads((scratch / "rest" / "tsconfig.json").read_text())
        assert config["files"] == [str((repo / "scripts" / "build.js").resolve())]
        parsed = _generated.Index()
        parsed.ParseFromString(data)
        assert [d.relative_path for d in parsed.documents] == ["src/a.ts", "scripts/build.js"]

    def test_when_the_projects_cover_every_file_there_is_one_run(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        _touch(repo / "tsconfig.json", "{}")
        _touch(repo / "src" / "a.ts")
        calls: List[List[Path]] = []

        def index(repo_root: Path, projects: List[Path], *, cwd: Path, log: Any) -> bytes:
            calls.append(list(projects))
            return _index_bytes("src/a.ts")

        index_repository(repo, tmp_path, log=lambda m: None, index=index)
        assert len(calls) == 1 and not (tmp_path / "rest").exists()

    def test_a_repository_with_no_project_is_indexed_through_the_rest_project(
        self, tmp_path: Path,
    ) -> None:
        repo, scratch = tmp_path / "repo", tmp_path / "scratch"
        _touch(repo / "index.js")
        scratch.mkdir()
        calls: List[List[Path]] = []

        def index(repo_root: Path, projects: List[Path], *, cwd: Path, log: Any) -> bytes:
            calls.append(list(projects))
            return b"" if not projects else _index_bytes("index.js")

        index_repository(repo, scratch, log=lambda m: None, index=index)
        assert calls == [[], [scratch / "rest"]]

    def test_the_default_indexer_is_the_real_one(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import hypergumbo_lang_scip_typescript.analyzer as analyzer_mod

        monkeypatch.setattr(analyzer_mod, "index_projects",
                            lambda repo_root, projects, *, cwd, log: b"")
        assert index_repository(tmp_path, tmp_path, log=lambda m: None) == b""


class TestTheGateOff:
    def test_disabled_is_an_honest_skip(self, tmp_path: Path) -> None:
        result = analyze_typescript_with_scip_impl(tmp_path, gate=lambda **kw: False)
        assert result.skipped is True and result.skip_reason_code == BACKEND_DISABLED

    def test_the_registered_entry_point_uses_the_real_gate(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Pinned off by the environment: the default is on, and whether this
        machine has the binary must not decide the test."""
        monkeypatch.setenv("HYPERGUMBO_SCIP_TYPESCRIPT", "0")
        result = analyze_typescript_with_scip(tmp_path)
        assert result.skipped is True and result.skip_reason_code == BACKEND_DISABLED
        assert result.skip_reason == "scip-typescript backend not enabled"

    def test_on_by_default_without_the_binary_is_a_quiet_skip_that_says_so(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """What a user without scip-typescript sees: nothing on stderr (the
        skip is ``backend_disabled``, routine), and a reason in the map."""
        monkeypatch.delenv("HYPERGUMBO_SCIP_TYPESCRIPT", raising=False)
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
        monkeypatch.setenv("PATH", str(tmp_path / "empty"))
        logged: List[str] = []
        result = analyze_typescript_with_scip_impl(tmp_path, log=logged.append)
        assert result.skipped is True and result.skip_reason_code == BACKEND_DISABLED
        assert result.skip_reason == (
            "scip-typescript backend on but not available: "
            "'scip-typescript' is not on PATH")
        assert logged == []


def _raising(exc: Exception) -> Any:
    def index(repo_root: Path, projects: List[Path], *, cwd: Path, log: Any) -> bytes:
        raise exc
    return index


class TestFailuresKeepTheirCode:
    def test_a_missing_binary_is_a_skip_with_the_install_steps(self, tmp_path: Path) -> None:
        """A backend switched on by config, not the flag, never passes the CLI's
        exit-2 gate, so this warning is where that user learns how to install."""
        logged: List[str] = []
        result = analyze_typescript_with_scip_impl(
            tmp_path, gate=lambda **kw: True, log=logged.append,
            index=_raising(ScipTypescriptNotInstalled("gone")))
        assert result.skipped is True and result.skip_reason_code == DEPENDENCY_UNAVAILABLE
        assert len(logged) == 1
        assert "did not run" in logged[0] and "hypergumbo install-backend scip-typescript" in logged[0]

    def test_a_refused_binary_is_a_skip_with_the_reason_and_no_install_steps(
        self, tmp_path: Path,
    ) -> None:
        """Installing the binary would not help: the repository supplied one."""
        logged: List[str] = []
        result = analyze_typescript_with_scip_impl(
            tmp_path, gate=lambda **kw: True, log=logged.append,
            index=_raising(ScipTypescriptRefused("'node' resolves inside the analysed repository")))
        assert result.skipped is True and result.skip_reason_code == DEPENDENCY_UNAVAILABLE
        assert "inside the analysed repository" in (result.skip_reason or "")
        assert len(logged) == 1 and "install-backend" not in logged[0]

    def test_bytes_that_are_no_index_are_a_crash_without_install_steps(self, tmp_path: Path) -> None:
        logged: List[str] = []
        result = analyze_typescript_with_scip_impl(
            tmp_path, gate=lambda **kw: True, log=logged.append,
            index=_raising(DecodeError("truncated")))
        assert result.skipped is True and result.skip_reason_code == PASS_CRASHED
        assert len(logged) == 1 and "--version" not in logged[0]

    def test_the_default_warning_channel_is_a_user_warning(self, tmp_path: Path) -> None:
        with pytest.warns(UserWarning, match="did not run"):
            analyze_typescript_with_scip_impl(
                tmp_path, gate=lambda **kw: True,
                index=_raising(ScipTypescriptNotInstalled("gone")))


class TestSuccess:
    def test_the_recording_translates_into_a_run_that_owns_every_record(self, tmp_path: Path) -> None:
        seen: dict = {}

        def index(repo_root: Path, projects: List[Path], *, cwd: Path, log: Any) -> bytes:
            seen["cwd_exists"] = Path(cwd).is_dir()
            return sample_project_index_bytes()

        result = analyze_typescript_with_scip_impl(tmp_path, gate=lambda **kw: True, index=index)
        assert result.skipped is False and result.run is not None
        assert seen == {"cwd_exists": True}
        assert result.symbols and all(s.origin_run_id == result.run.execution_id for s in result.symbols)
        assert result.edges and all(e.origin_run_id == result.run.execution_id for e in result.edges)
        assert result.run.silence_reason != UNREPORTED

    def test_a_project_that_could_not_be_indexed_is_recorded_on_the_run(self, tmp_path: Path) -> None:
        logged: List[str] = []

        def index(repo_root: Path, projects: List[Path], *, cwd: Path, log: Any) -> bytes:
            log("scip-typescript could not index /repo/broken: exited 1")
            return sample_project_index_bytes()

        result = analyze_typescript_with_scip_impl(
            tmp_path, gate=lambda **kw: True, index=index, log=logged.append)
        assert result.skipped is False and result.run is not None
        assert logged == ["scip-typescript could not index /repo/broken: exited 1"]
        assert "could not index" in json.dumps(result.run.to_dict())

    def test_no_symbols_on_a_tree_with_sources_is_a_warning_not_a_skip(self, tmp_path: Path) -> None:
        _touch(tmp_path / "a.ts", "export const x = 1;\n")
        logged: List[str] = []
        result = analyze_typescript_with_scip_impl(
            tmp_path, gate=lambda **kw: True, log=logged.append,
            index=lambda repo_root, projects, *, cwd, log: b"",
            translate=lambda b, *, run_id, log=None, **_: ([], []))
        assert result.skipped is False and result.run is not None and result.symbols == []
        assert logged and "produced no symbols" in logged[0]
        # Not ``no_candidate_construct``: that says the files were read and
        # held nothing. An index with no symbols for a tree with sources in it
        # says the indexer saw no files.
        assert result.run.silence_reason == UNREPORTED

    def test_no_symbols_on_a_tree_without_sources_is_a_routine_silence(self, tmp_path: Path) -> None:
        logged: List[str] = []
        result = analyze_typescript_with_scip_impl(
            tmp_path, gate=lambda **kw: True, log=logged.append,
            index=lambda repo_root, projects, *, cwd, log: b"")
        assert result.skipped is False and result.run is not None
        assert logged == [] and result.run.silence_reason == NO_CANDIDATE_CONSTRUCT


def test_the_scratch_dir_comes_from_the_tmp_artifact_zone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The index output directory is the ``tmp_artifact`` wrapper's, not a raw
    ``tempfile.TemporaryDirectory`` outside every zone."""
    import hypergumbo_lang_scip_typescript.analyzer as analyzer_mod

    scratch = tmp_path / "scratch"
    scratch.mkdir()
    prefixes: List[object] = []

    @contextlib.contextmanager
    def zone_dir(*, prefix: Any = None) -> Any:
        prefixes.append(prefix)
        yield str(scratch)

    monkeypatch.setattr(analyzer_mod, "tmp_artifact_dir", zone_dir)
    cwds: List[Path] = []

    def index(repo_root: Path, projects: List[Path], *, cwd: Path, log: Any) -> bytes:
        cwds.append(cwd)
        return b""

    repo = tmp_path / "repo"
    repo.mkdir()
    analyze_typescript_with_scip_impl(
        repo, gate=lambda **kw: True, index=index, log=lambda m: None)
    assert prefixes == ["hypergumbo-scip-typescript-"]
    assert cwds == [scratch]
