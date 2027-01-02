# SPDX-License-Identifier: AGPL-3.0-or-later
"""The registered ``scip_typescript`` analyzer: its registration and what it indexes.

How a run ends is every backend's: core's ``test_backend_runner``.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, List

import pytest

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
from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_lang_scip_typescript.analyzer import index_repository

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
