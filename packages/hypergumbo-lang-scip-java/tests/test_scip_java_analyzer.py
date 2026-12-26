# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-scip-java/src/hypergumbo_lang_scip_java/analyzer.py
"""The registered ``scip_java`` analyzer: registration, skips, failures, success."""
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
from hypergumbo_lang_mainstream.jvm_merge_key import jvm_member_key
from hypergumbo_lang_scip_java.analyzer import analyze_jvm_with_scip, analyze_jvm_with_scip_impl
from hypergumbo_lang_scip_java.invoke import (
    ScipJavaInvocationFailed,
    ScipJavaNoBuild,
    ScipJavaNotInstalled,
)

from recorded_scip_java_0_14_2 import sample_index_bytes


def _touch(path: Path, text: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _raising(exc: Exception) -> Any:
    def index(repo_root: Path, *, scratch: Path, log: Any) -> bytes:
        raise exc
    return index


class TestRegistration:
    def test_it_is_a_second_executing_backend_for_java_and_kotlin(self) -> None:
        ensure_discovered()
        a = get_analyzer("scip_java")
        assert a is not None
        assert sorted(a.languages) == ["java", "kotlin"]
        assert a.backend == "scip" and a.emits_origin == "scip"
        assert a.executes_analysed_code is True
        assert isinstance(a.merge, MergeAnchor) and a.merge.span_role == SPAN_ROLE_TOKEN
        assert a.merge.name_key is jvm_member_key

    @pytest.mark.parametrize("language", ["java", "kotlin"])
    def test_the_syntax_arm_is_the_incumbent_and_declares_the_same_key(self, language: str) -> None:
        ensure_discovered()
        participants = merge_participants(language)
        assert [p.name for p in incumbent_first(participants)] == [language, "scip_java"]
        syntax = get_analyzer(language)
        assert syntax is not None and isinstance(syntax.merge, MergeAnchor)
        assert syntax.merge.span_role == SPAN_ROLE_ITEM and syntax.merge.name_key is jvm_member_key

    def test_scala_is_not_claimed(self) -> None:
        ensure_discovered()
        assert [p.name for p in merge_participants("scala")] in ([], ["scala"])


class TestTheGateOff:
    def test_disabled_is_an_honest_skip(self, tmp_path: Path) -> None:
        def never(*a: Any, **kw: Any) -> bytes:
            raise AssertionError("indexed with the gate off")

        result = analyze_jvm_with_scip_impl(tmp_path, gate=lambda **kw: False, index=never)
        assert result.skipped is True and result.skip_reason_code == BACKEND_DISABLED

    def test_the_registered_entry_point_uses_the_real_gate(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("HYPERGUMBO_SCIP_JAVA", raising=False)
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
        result = analyze_jvm_with_scip(tmp_path)  # no flag, no env, no grant: off
        assert result.skipped is True and result.skip_reason_code == BACKEND_DISABLED


class TestFailuresKeepTheirCode:
    def test_a_missing_launcher_is_a_skip_with_the_install_steps(self, tmp_path: Path) -> None:
        """A backend switched on by a trust grant never passes the CLI's
        exit-2 gate, so this warning is where that user learns how to install."""
        logged: List[str] = []
        result = analyze_jvm_with_scip_impl(
            tmp_path, gate=lambda **kw: True, log=logged.append,
            index=_raising(ScipJavaNotInstalled("gone")))
        assert result.skipped is True and result.skip_reason_code == DEPENDENCY_UNAVAILABLE
        assert len(logged) == 1
        assert "did not run" in logged[0] and "hypergumbo install-backend scip-java" in logged[0]

    def test_a_refused_launcher_says_why_and_carries_no_install_steps(self, tmp_path: Path) -> None:
        """Installing does not help when the answer is the repository's own."""
        from hypergumbo_lang_scip_java.invoke import ScipJavaRefused

        logged: List[str] = []
        result = analyze_jvm_with_scip_impl(
            tmp_path, gate=lambda **kw: True, log=logged.append,
            index=_raising(ScipJavaRefused("'scip-java' resolves inside the analysed repository")))
        assert result.skipped is True and result.skip_reason_code == DEPENDENCY_UNAVAILABLE
        assert len(logged) == 1 and "inside the analysed repository" in logged[0]
        assert "install-backend" not in logged[0]

    def test_no_build_is_unavailable_without_install_steps(self, tmp_path: Path) -> None:
        logged: List[str] = []
        result = analyze_jvm_with_scip_impl(
            tmp_path, gate=lambda **kw: True, log=logged.append,
            index=_raising(ScipJavaNoBuild("no pom.xml")))
        assert result.skipped is True and result.skip_reason_code == DEPENDENCY_UNAVAILABLE
        assert len(logged) == 1 and "no pom.xml" in logged[0] and "--version" not in logged[0]

    def test_a_build_that_exits_zero_and_leaves_no_index_is_unreported(self, tmp_path: Path) -> None:
        """Not a crash and not a missing dependency: the declared residue, as
        the other backends report an indexer that exits 0 and writes nothing."""
        from hypergumbo_lang_scip_java.invoke import ScipJavaNoOutput

        logged: List[str] = []
        result = analyze_jvm_with_scip_impl(
            tmp_path, gate=lambda **kw: True, log=logged.append,
            index=_raising(ScipJavaNoOutput("exited 0 but wrote no index.scip", b"ok")))
        assert result.skipped is True and result.skip_reason_code == UNREPORTED
        assert len(logged) == 1 and "install-backend" not in logged[0]

    def test_it_says_the_build_is_running_before_it_runs(self, tmp_path: Path, capsys) -> None:
        said: list = []

        def index(repo_root: Path, *, scratch: Path, log: Any) -> bytes:
            said.append(capsys.readouterr().err)
            raise ScipJavaNoBuild("stop here")

        analyze_jvm_with_scip_impl(tmp_path, gate=lambda **_: True, index=index, log=lambda _m: None)
        assert said[0].startswith(f"scip-java is running the build of {tmp_path} as you")
        analyze_jvm_with_scip_impl(tmp_path, gate=lambda **_: False, index=index)
        assert capsys.readouterr().err == "", "nothing runs, nothing is said"

    @pytest.mark.parametrize("exc", [
        ScipJavaInvocationFailed("exited 1", b"BUILD FAILURE", returncode=1),
        DecodeError("truncated"),
    ])
    def test_a_failed_build_or_bytes_that_are_no_index_are_a_crash(
        self, tmp_path: Path, exc: Exception,
    ) -> None:
        logged: List[str] = []
        result = analyze_jvm_with_scip_impl(
            tmp_path, gate=lambda **kw: True, log=logged.append, index=_raising(exc))
        assert result.skipped is True and result.skip_reason_code == PASS_CRASHED
        assert len(logged) == 1 and "--version" not in logged[0]

    def test_the_default_warning_channel_is_a_user_warning(self, tmp_path: Path) -> None:
        with pytest.warns(UserWarning, match="did not run"):
            analyze_jvm_with_scip_impl(
                tmp_path, gate=lambda **kw: True, index=_raising(ScipJavaNotInstalled("gone")))


class TestSuccess:
    def test_the_recording_translates_into_a_run_that_owns_every_record(self, tmp_path: Path) -> None:
        seen: dict = {}

        def index(repo_root: Path, *, scratch: Path, log: Any) -> bytes:
            seen["scratch_exists"] = Path(scratch).is_dir()
            return sample_index_bytes("maven_sample")

        result = analyze_jvm_with_scip_impl(tmp_path, gate=lambda **kw: True, index=index)
        assert result.skipped is False and result.run is not None
        assert seen == {"scratch_exists": True}
        assert len(result.symbols) == 24
        assert all(s.origin_run_id == result.run.execution_id for s in result.symbols)
        assert result.edges and all(e.origin_run_id == result.run.execution_id for e in result.edges)
        assert result.run.silence_reason != UNREPORTED

    def test_a_build_that_failed_in_part_is_recorded_on_the_run(self, tmp_path: Path) -> None:
        logged: List[str] = []

        def index(repo_root: Path, *, scratch: Path, log: Any) -> bytes:
            log("scip-java index (gradle) exited 1 on /repo but wrote an index")
            return sample_index_bytes("gradle_sample")

        result = analyze_jvm_with_scip_impl(
            tmp_path, gate=lambda **kw: True, index=index, log=logged.append)
        assert result.skipped is False and result.run is not None
        assert logged == ["scip-java index (gradle) exited 1 on /repo but wrote an index"]
        assert "wrote an index" in json.dumps(result.run.to_dict())

    @pytest.mark.parametrize("source", ["src/A.java", "src/a.kt"])
    def test_no_symbols_on_a_tree_with_sources_is_a_warning_not_a_skip(
        self, tmp_path: Path, source: str,
    ) -> None:
        _touch(tmp_path / source, "class A\n")
        logged: List[str] = []
        result = analyze_jvm_with_scip_impl(
            tmp_path, gate=lambda **kw: True, log=logged.append,
            index=lambda repo_root, *, scratch, log: b"")
        assert result.skipped is False and result.run is not None and result.symbols == []
        assert logged and "produced no symbols" in logged[0]
        assert result.run.silence_reason == UNREPORTED

    def test_no_symbols_on_a_tree_without_sources_is_a_routine_silence(self, tmp_path: Path) -> None:
        logged: List[str] = []
        result = analyze_jvm_with_scip_impl(
            tmp_path, gate=lambda **kw: True, log=logged.append,
            index=lambda repo_root, *, scratch, log: b"")
        assert result.skipped is False and result.run is not None
        assert logged == [] and result.run.silence_reason == NO_CANDIDATE_CONSTRUCT


def test_the_scratch_dir_comes_from_the_tmp_artifact_zone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hypergumbo_lang_scip_java.analyzer as analyzer_mod

    scratch = tmp_path / "scratch"
    scratch.mkdir()
    prefixes: List[object] = []

    @contextlib.contextmanager
    def zone_dir(*, prefix: Any = None) -> Any:
        prefixes.append(prefix)
        yield str(scratch)

    monkeypatch.setattr(analyzer_mod, "tmp_artifact_dir", zone_dir)
    seen: List[Path] = []

    def index(repo_root: Path, *, scratch: Path, log: Any) -> bytes:
        seen.append(scratch)
        return b""

    analyze_jvm_with_scip_impl(tmp_path, gate=lambda **kw: True, index=index)
    assert prefixes == ["hypergumbo-scip-java-"] and seen == [scratch]


def test_the_default_indexer_is_the_launch_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no indexer injected, the analyzer calls ``run_scip_java_index``:
    here with no launcher on PATH, so it is the launch code's own refusal.

    The launcher is also looked for among hypergumbo's own backend programs
    (under ``XDG_DATA_HOME``), where ``install-backend scip-java`` puts it: that
    folder is named here, and empty, so a machine with the backend installed
    gets the same refusal."""
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    logged: List[str] = []
    result = analyze_jvm_with_scip_impl(tmp_path, gate=lambda **kw: True, log=logged.append)
    assert result.skip_reason_code == DEPENDENCY_UNAVAILABLE
    assert "'scip-java' is not on PATH" in (result.skip_reason or "")
