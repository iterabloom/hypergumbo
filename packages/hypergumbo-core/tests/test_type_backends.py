# SPDX-License-Identifier: AGPL-3.0-or-later
"""What every described type-checker backend has in common, over each of them.

Every list of backends in core is read from ``TYPE_BACKENDS``, so these tests
run once per description, and a backend added to it is tested by being there.
``test_a_backend_from_its_description.py`` adds one that does not exist.
"""
# covers: packages/hypergumbo-core/src/hypergumbo_core/type_backends.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/backend_selection.py
from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Dict, Iterator, Optional
from unittest.mock import patch

import pytest

from hypergumbo_core import type_backends
from hypergumbo_core.backend_selection import (
    BACKEND_NAMES,
    backend_decision,
    backend_enabled,
    backend_runs,
    resolved_backend_set,
)
from hypergumbo_core.cli import BACKEND_CHOICES, build_parser, main
from hypergumbo_core.type_backends import OFF_FLAGS, TYPE_BACKENDS, TypeBackend, producers_of, type_backend

EACH = pytest.mark.parametrize("one", TYPE_BACKENDS, ids=lambda one: one.program)
#: Those a config file may switch: they run none of the repository's code.
PREFERENCES = [one for one in TYPE_BACKENDS if one.runs_code is None]
GRANTS = [one for one in TYPE_BACKENDS if one.runs_code is not None]
EACH_PREFERENCE = pytest.mark.parametrize("one", PREFERENCES, ids=lambda one: one.program)
EACH_GRANT = pytest.mark.parametrize("one", GRANTS, ids=lambda one: one.program)
#: The probe of each, as tests elsewhere stand in for it.
PROBES = {one.name: f"hypergumbo_core.{one.name}_install.is_{one.name}_available"
          for one in TYPE_BACKENDS}


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "repo").mkdir()
    return tmp_path / "repo"


@pytest.fixture
def env(tmp_path: Path) -> Dict[str, str]:
    return {"XDG_CONFIG_HOME": str(tmp_path / "xdg")}


@pytest.fixture
def registered() -> Iterator[None]:
    """The config tiers read ``backends.<name>`` against the registry. These
    registrations declare what the backend packages' own ones declare."""
    from hypergumbo_core.analyze import registry as reg
    from hypergumbo_core.analyze.base import AnalysisResult
    from hypergumbo_core.analyze.registry import SPAN_ROLE_TOKEN, MergeAnchor, as_emitted, register_analyzer

    saved, saved_flag = dict(reg._ANALYZER_REGISTRY), reg._discovered
    reg._ANALYZER_REGISTRY.clear()
    reg._discovered = True
    for one in TYPE_BACKENDS:
        register_analyzer(
            one.name, languages=list(one.languages), backend="scip", priority=45,
            executes_analysed_code=one.runs_code is not None,
            starts_programs_in_project=one.starts_programs_in_project,
            merge=MergeAnchor(name_key=as_emitted, span_role=SPAN_ROLE_TOKEN),
        )(lambda root: AnalysisResult(symbols=[], edges=[], run=None))
    yield
    reg._ANALYZER_REGISTRY.clear()
    reg._ANALYZER_REGISTRY.update(saved)
    reg._discovered = saved_flag


class TestTheNames:
    def test_what_is_derived_from_the_program(self) -> None:
        go = type_backend("scip-go")
        assert go is type_backend("scip_go")
        assert (go.name, go.variable, go.package) == ("scip_go", "HYPERGUMBO_SCIP_GO", "hypergumbo_lang_scip_go")
        assert go.on_flags == {"scip-go", "scip_go"} and go.off_flags == OFF_FLAGS

    def test_no_two_answer_to_the_same_word(self) -> None:
        words = [word for one in TYPE_BACKENDS for word in one.on_flags]
        assert len(words) == len(set(words)) and not set(words) & OFF_FLAGS

    def test_the_backend_names_are_the_descriptions_sorted(self) -> None:
        assert list(BACKEND_NAMES) == sorted(one.name for one in TYPE_BACKENDS)

    def test_the_producers_of_a_language_are_the_built_in_one_and_its_backends(self) -> None:
        assert producers_of("java") == ["java", "scip_java"]
        assert producers_of("kotlin") == ["kotlin", "scip_java"]
        assert producers_of("javascript") == ["javascript", "scip_typescript"]
        assert producers_of("cobol") == ["cobol"]

    @EACH
    def test_it_is_a_choice_of_the_flag(self, one: TypeBackend) -> None:
        assert one.program in BACKEND_CHOICES
        assert build_parser().parse_args(["--backend", one.program, "cache-status"]).backend == one.program


class TestTheSwitch:
    @EACH
    def test_the_flag_outranks_the_environment_both_ways(self, one: TypeBackend) -> None:
        for word in one.on_flags:
            assert backend_decision(one.name, flag_choice=word, environ={one.variable: "0"}) is True
        for word in one.off_flags:
            assert backend_decision(one.name, flag_choice=word, environ={one.variable: "1"}) is False
        assert backend_decision(one.name, environ={one.variable: "yes"}) is True
        assert backend_decision(one.name, environ={one.variable: "garbage"}) is False

    @EACH
    def test_another_backends_flag_or_variable_says_nothing_about_it(self, one: TypeBackend) -> None:
        for other in TYPE_BACKENDS:
            if other is not one:
                assert backend_decision(one.name, flag_choice=other.program, environ={other.variable: "1"}) is None

    def test_without_an_environment_given_the_process_s_own_is_read(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("HYPERGUMBO_SCIP_JAVA", "1")
        assert backend_decision("scip_java") is True
        monkeypatch.delenv("HYPERGUMBO_SCIP_JAVA")
        assert backend_decision("scip_java") is None

    @EACH_PREFERENCE
    def test_a_preference_is_on_until_someone_turns_it_off(
        self, one: TypeBackend, repo: Path, env: Dict[str, str], tmp_path: Path, registered: None,
    ) -> None:
        assert backend_enabled(one.name, environ=env, repo_root=repo) is True
        assert backend_enabled(one.name, environ={**env, one.variable: "0"}, repo_root=repo) is False
        _write(tmp_path / "xdg" / "hypergumbo" / "config.toml", f"[backends]\n{one.name} = false\n")
        assert backend_enabled(one.name, environ=env, repo_root=repo) is False
        assert backend_enabled(one.name, environ={**env, one.variable: "1"}, repo_root=repo) is True
        assert backend_decision(one.name, environ=env) is None  # no repository, no config tier

    @EACH_PREFERENCE
    @pytest.mark.parametrize("value", ["true", "false"])
    def test_the_analysed_project_may_choose_only_what_starts_nothing_in_it(
        self, one: TypeBackend, value: str, repo: Path, env: Dict[str, str], registered: None,
    ) -> None:
        """``run_survey`` reports the refused file at exit 2; here the tier abstains."""
        from hypergumbo_core.user_config import ConfigError, load_layered_config

        _write(repo / ".hypergumbo.toml", f"[backends]\n{one.name} = {value}\n")
        decision = backend_decision(one.name, environ=env, repo_root=repo)
        if one.starts_programs_in_project:
            with pytest.raises(ConfigError, match=one.name):
                load_layered_config(repo_root=repo, environ=env)
            assert decision is None
        else:
            assert decision is (value == "true")

    def test_the_project_s_file_outranks_the_user_s(
        self, repo: Path, env: Dict[str, str], tmp_path: Path, registered: None,
    ) -> None:
        _write(tmp_path / "xdg" / "hypergumbo" / "config.toml", "[backends]\nscip_typescript = true\n")
        _write(repo / ".hypergumbo.toml", "[backends]\nscip_typescript = false\n")
        assert backend_decision("scip_typescript", environ=env, repo_root=repo) is False

    def test_a_file_that_does_not_parse_is_no_opinion_here(
        self, env: Dict[str, str], repo: Path, tmp_path: Path, registered: None,
    ) -> None:
        _write(tmp_path / "xdg" / "hypergumbo" / "config.toml", "[backends\n")
        assert backend_decision("scip_python", environ=env, repo_root=repo) is None

    @EACH_GRANT
    def test_what_runs_the_repository_s_code_is_off_until_trusted_or_asked_for(
        self, one: TypeBackend, repo: Path, env: Dict[str, str], tmp_path: Path, registered: None,
    ) -> None:
        from hypergumbo_core.backend_trust import record_decision

        env = {**env, "XDG_STATE_HOME": str(tmp_path / "state"), "HOME": str(tmp_path)}
        assert backend_enabled(one.name, environ=env, repo_root=repo) is False
        # No config file can turn it on.
        _write(tmp_path / "xdg" / "hypergumbo" / "config.toml", f"[backends]\n{one.name} = true\n")
        assert backend_decision(one.name, environ=env, repo_root=repo) is None
        record_decision(repo, one.name, granted=True, environ=env)
        assert backend_decision(one.name, environ=env, repo_root=repo) is True
        assert backend_decision(one.name, environ=env) is None  # a grant is for a repository
        assert backend_decision(one.name, environ={**env, one.variable: "0"}, repo_root=repo) is False
        assert backend_decision(one.name, flag_choice="tree-sitter", environ=env, repo_root=repo) is False


class TestWhetherItRuns:
    @EACH
    def test_on_and_there(self, one: TypeBackend, repo: Path) -> None:
        on = {one.variable: "1"}
        assert backend_runs(one.name, repo, environ=on, has_program=lambda _name: True) is True
        assert backend_runs(one.name, repo, environ=on, has_program=lambda _name: False) is False

    @EACH
    def test_off_it_is_not_looked_for(self, one: TypeBackend, repo: Path) -> None:
        def never(_name: str) -> bool:
            raise AssertionError("looked for a program that is off")

        assert backend_runs(one.name, repo, environ={one.variable: "0"}, has_program=never) is False

    @EACH
    def test_the_probe_is_the_real_one_and_gets_the_repository(
        self, one: TypeBackend, repo: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        asked: list[Optional[Path]] = []

        def probe(*, repo_root: Optional[Path] = None) -> bool:
            asked.append(repo_root)
            return True

        monkeypatch.setattr(PROBES[one.name], probe)
        assert backend_runs(one.name, repo, environ={one.variable: "1"}) is True
        assert asked == [repo]

    @EACH
    def test_one_that_is_missing_says_why(self, one: TypeBackend, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(PROBES[one.name], lambda **_: False)
        monkeypatch.setenv("PATH", str(repo.parent / "nothing"))
        why = one.missing(repo)
        assert why and not one.has_program(repo)

    def test_one_with_a_supplied_index_runs_whatever_its_switch_says(self, repo: Path, tmp_path: Path) -> None:
        from hypergumbo_core import supplied_index

        def supplied(_root: Optional[Path], _env: object) -> frozenset[str]:
            return frozenset({"scip_go"})

        with patch.object(supplied_index, "supplied_backends", supplied):
            assert backend_runs("scip_go", repo, environ={"HYPERGUMBO_SCIP_GO": "0"}) is True

    def test_the_set_is_in_the_order_the_descriptions_are(self, repo: Path) -> None:
        """The results cache is keyed on it: another order is another key."""
        everything = {one.variable: "1" for one in TYPE_BACKENDS}
        assert resolved_backend_set(repo_root=repo, environ=everything, has_program=lambda _name: True) == (
            "rust_analyzer", "scip_python", "scip_typescript", "scip_go", "scip_java")
        assert resolved_backend_set(
            repo_root=repo, environ=everything, has_program=lambda name: name == "scip_go") == ("scip_go",)
        nothing = {one.variable: "0" for one in TYPE_BACKENDS}
        assert resolved_backend_set(repo_root=repo, environ=nothing) == ()


class TestTheFlagOnTheCommandLine:
    @pytest.fixture(autouse=True)
    def _scrub(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for one in TYPE_BACKENDS:
            monkeypatch.delenv(one.variable, raising=False)

    @EACH
    @pytest.mark.parametrize("package, program", [(False, True), (True, False)])
    def test_a_missing_half_exits_two_saying_how_to_set_it_up(
        self, one: TypeBackend, package: bool, program: bool, capsys: pytest.CaptureFixture[str],
    ) -> None:
        with patch.object(TypeBackend, "has_package", lambda _self: package), \
             patch(PROBES[one.name], return_value=program):
            with pytest.raises(SystemExit) as exited:
                main(["--backend", one.program, "cache-status", "--quiet"])
        assert exited.value.code == 2 and one.variable not in os.environ
        err = capsys.readouterr().err
        assert f"--backend {one.program} isn't set up yet" in err
        assert f"hypergumbo install-backend {one.program}" in err

    @EACH
    def test_both_halves_there_sets_its_variable_and_no_other(self, one: TypeBackend) -> None:
        with patch.object(TypeBackend, "has_package", lambda _self: True), \
             patch(PROBES[one.name], return_value=True), \
             patch("hypergumbo_core.cli.cmd_cache_status", return_value=0):
            assert main(["--backend", one.program, "cache-status", "--quiet"]) == 0
        assert {other.name for other in TYPE_BACKENDS if other.variable in os.environ} == {one.name}
        assert os.environ[one.variable] == "1"

    def test_tree_sitter_turns_every_one_off(self) -> None:
        with patch("hypergumbo_core.cli.cmd_cache_status", return_value=0):
            assert main(["--backend", "tree-sitter", "cache-status", "--quiet"]) == 0
        assert {os.environ.get(one.variable) for one in TYPE_BACKENDS} == {"0"}


class TestOneThatRunsCodeInSomeRepositoriesOnly:
    """scip-clang reads a compile database that is there and runs nothing; only
    a repository with none needs its own build. ``only_where_found`` says so."""

    def _one(self, only_where_found: bool, found: Callable[[Path], Optional[str]]) -> TypeBackend:
        from dataclasses import replace

        rust = type_backend("rust_analyzer")
        assert rust.runs_code is not None
        return replace(rust, runs_code=replace(rust.runs_code, only_where_found=only_where_found, found=found))

    def test_it_is_on_where_it_runs_nothing(self, repo: Path) -> None:
        assert self._one(True, lambda _root: None).on_by_default(repo) is True
        assert self._one(True, lambda _root: "a CMake build").on_by_default(repo) is False
        assert self._one(True, lambda _root: None).on_by_default(None) is False

    def test_the_others_are_off_everywhere(self, repo: Path) -> None:
        assert self._one(False, lambda _root: None).on_by_default(repo) is False


class TestThePackageHalf:
    def test_it_looks_the_module_up_and_imports_nothing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        asked: list[str] = []

        def find_spec(name: str) -> Optional[object]:
            asked.append(name)
            return object() if name == "hypergumbo_lang_scip_go" else None

        monkeypatch.setattr(type_backends.importlib.util, "find_spec", find_spec)
        assert type_backend("scip_go").has_package() is True
        assert type_backend("scip_java").has_package() is False
        assert asked == ["hypergumbo_lang_scip_go", "hypergumbo_lang_scip_java"]
