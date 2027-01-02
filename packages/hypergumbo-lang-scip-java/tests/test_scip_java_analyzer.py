# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-scip-java/src/hypergumbo_lang_scip_java/analyzer.py
"""The registered ``scip_java`` analyzer: its registration, and what it says before the build runs.

How a run ends is every backend's: core's ``test_backend_runner``.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, List

import pytest

from hypergumbo_core.analyze.registry import (
    SPAN_ROLE_ITEM,
    SPAN_ROLE_TOKEN,
    MergeAnchor,
    ensure_discovered,
    get_analyzer,
    incumbent_first,
    merge_participants,
)
from hypergumbo_core.backend_runner import run_backend
from hypergumbo_core.pass_silence import NO_CANDIDATE_CONSTRUCT, UNREPORTED
from hypergumbo_lang_mainstream.jvm_merge_key import jvm_member_key
from hypergumbo_lang_scip_java import analyzer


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


def test_it_says_the_build_is_running_before_it_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    said: List[str] = []

    def index(repo_root: Path, *, scratch: Path, log: Any) -> bytes:
        said.append(capsys.readouterr().err)
        return b""

    monkeypatch.setattr(analyzer, "run_scip_java_index", index)
    run_backend(analyzer.ARM, tmp_path, gate=lambda _name, _root: True)
    assert said[0].startswith(f"scip-java is running the build of {tmp_path} as you")
    run_backend(analyzer.ARM, tmp_path, gate=lambda _name, _root: False)
    assert capsys.readouterr().err == "", "nothing runs, nothing is said"


@pytest.mark.parametrize("source, silence", [
    ("src/A.java", UNREPORTED), ("src/a.kt", UNREPORTED), ("README.md", NO_CANDIDATE_CONSTRUCT),
])
def test_java_and_kotlin_files_are_what_it_expects_to_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str, silence: str,
) -> None:
    path = tmp_path / source
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("class A\n")
    monkeypatch.setattr(analyzer, "run_scip_java_index", lambda *_a, **_k: b"")
    result = run_backend(analyzer.ARM, tmp_path, gate=lambda _name, _root: True, log=lambda _m: None)
    assert result.run is not None and result.run.silence_reason == silence
