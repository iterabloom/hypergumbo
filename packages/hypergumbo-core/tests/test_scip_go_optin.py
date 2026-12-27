# SPDX-License-Identifier: AGPL-3.0-or-later
"""The scip-go backend's selection and its CLI arm.

Its indexer executes nothing of the analysed repository, so its switch is a
preference: flag > environment > ``[backends] scip_go`` in the user's config >
a built-in default of ON. It starts ``go`` with the module as its directory, so
its registration declares ``starts_programs_in_project`` and the analysed
repository's own ``.hypergumbo.toml`` may not carry the key.
``--backend scip-go`` is gated on the wrapper package and on the program;
``--backend tree-sitter`` is an explicit OFF.
"""
# covers: packages/hypergumbo-core/src/hypergumbo_core/backend_selection.py
from __future__ import annotations

import os
from pathlib import Path
from typing import Iterator
from unittest.mock import patch

import pytest

from hypergumbo_core.backend_selection import (
    BACKEND_NAMES,
    RUST_ANALYZER_ENV_VAR,
    SCIP_GO_DEFAULT,
    SCIP_GO_ENV_VAR,
    SCIP_PYTHON_ENV_VAR,
    SCIP_TYPESCRIPT_ENV_VAR,
    resolve_scip_go_optin,
    resolve_scip_python_optin,
    resolve_scip_typescript_optin,
    resolved_backend_set,
    scip_go_enabled,
)
from hypergumbo_core.cli import BACKEND_CHOICES, build_parser, main

ENV = SCIP_GO_ENV_VAR
#: The two others that are on once installed, off.
OTHERS_OFF = {SCIP_PYTHON_ENV_VAR: "0", SCIP_TYPESCRIPT_ENV_VAR: "0"}


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def a_registered_go_arm() -> Iterator[None]:
    """The config tiers read ``backends.<name>`` against the registry: this
    registration declares what the backend package's own one declares."""
    from hypergumbo_core.analyze import registry as reg
    from hypergumbo_core.analyze.base import AnalysisResult
    from hypergumbo_core.analyze.registry import (
        SPAN_ROLE_TOKEN, MergeAnchor, as_emitted, register_analyzer,
    )

    saved, saved_flag = dict(reg._ANALYZER_REGISTRY), reg._discovered
    reg._ANALYZER_REGISTRY.clear()
    reg._discovered = True
    register_analyzer("scip_go", languages=["go"], backend="scip", priority=45,
                      starts_programs_in_project=True,
                      merge=MergeAnchor(name_key=as_emitted, span_role=SPAN_ROLE_TOKEN))(
        lambda root: AnalysisResult(symbols=[], edges=[], run=None))
    yield
    reg._ANALYZER_REGISTRY.clear()
    reg._ANALYZER_REGISTRY.update(saved)
    reg._discovered = saved_flag


class TestTheOptin:
    def test_the_flag_outranks_the_environment_both_ways(self) -> None:
        assert ENV == "HYPERGUMBO_SCIP_GO"
        assert resolve_scip_go_optin(flag_choice="scip-go", environ={ENV: "0"}) is True
        assert resolve_scip_go_optin(flag_choice="scip_go", environ={}) is True
        assert resolve_scip_go_optin(flag_choice="tree-sitter", environ={ENV: "1"}) is False
        assert resolve_scip_go_optin(environ={ENV: "yes"}) is True
        assert resolve_scip_go_optin(environ={ENV: "garbage"}) is False

    def test_each_backends_flag_says_nothing_about_another(self) -> None:
        for other in ("scip-python", "scip-typescript", "scip-java", "rust-analyzer"):
            assert resolve_scip_go_optin(flag_choice=other, environ={}) is None
        assert resolve_scip_python_optin(flag_choice="scip-go", environ={}) is None
        assert resolve_scip_typescript_optin(flag_choice="scip-go", environ={}) is None

    def test_the_users_config_is_consulted_below_the_environment(
        self, tmp_path: Path, a_registered_go_arm: None,
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        env = {"XDG_CONFIG_HOME": str(tmp_path / "xdg")}
        _write(tmp_path / "xdg" / "hypergumbo" / "config.toml", "[backends]\nscip_go = false\n")
        assert resolve_scip_go_optin(environ=env, repo_root=repo) is False
        assert resolve_scip_go_optin(environ={**env, ENV: "1"}, repo_root=repo) is True
        assert resolve_scip_go_optin(environ=env) is None  # no repo, no config tier

    @pytest.mark.parametrize("value", ["true", "false"])
    def test_the_analysed_repository_may_not_choose(
        self, tmp_path: Path, a_registered_go_arm: None, value: str,
    ) -> None:
        """The file is refused (``run_survey`` reports it at exit 2); here the tier abstains."""
        from hypergumbo_core.user_config import ConfigError, load_layered_config

        repo = tmp_path / "repo"
        env = {"XDG_CONFIG_HOME": str(tmp_path / "xdg")}
        _write(repo / ".hypergumbo.toml", f"[backends]\nscip_go = {value}\n")
        with pytest.raises(ConfigError, match="scip_go"):
            load_layered_config(repo_root=repo, environ=env)
        assert resolve_scip_go_optin(environ=env, repo_root=repo) is None


class TestOnByDefault:
    def test_the_default_is_on_and_every_tier_can_turn_it_off(
        self, tmp_path: Path, a_registered_go_arm: None,
    ) -> None:
        env = {"XDG_CONFIG_HOME": str(tmp_path / "xdg")}
        repo = tmp_path / "repo"
        repo.mkdir()
        assert SCIP_GO_DEFAULT is True
        assert scip_go_enabled(environ=env, repo_root=repo) is True
        assert scip_go_enabled(environ={**env, ENV: "0"}, repo_root=repo) is False
        assert scip_go_enabled(flag_choice="tree-sitter", environ=env, repo_root=repo) is False
        _write(tmp_path / "xdg" / "hypergumbo" / "config.toml", "[backends]\nscip_go = false\n")
        assert scip_go_enabled(environ=env, repo_root=repo) is False


class TestTheResolvedBackendSet:
    def test_it_names_the_arm_when_it_will_run(self, tmp_path: Path) -> None:
        env = {RUST_ANALYZER_ENV_VAR: "1", SCIP_PYTHON_ENV_VAR: "1", SCIP_TYPESCRIPT_ENV_VAR: "1", ENV: "1"}
        probes = {"is_available": lambda: True, "is_scip_python_available": lambda: True,
                  "is_scip_typescript_available": lambda: True}
        with_go = resolved_backend_set(repo_root=tmp_path, environ=env, is_scip_go_available=lambda: True, **probes)
        assert with_go == ("rust_analyzer", "scip_python", "scip_typescript", "scip_go")
        assert set(with_go) <= set(BACKEND_NAMES) and list(BACKEND_NAMES) == sorted(BACKEND_NAMES)
        assert resolved_backend_set(
            repo_root=tmp_path, environ=env, is_scip_go_available=lambda: False, **probes,
        ) == ("rust_analyzer", "scip_python", "scip_typescript")

    def test_off_is_not_probed_and_silence_is_on(self, tmp_path: Path, a_registered_go_arm: None) -> None:
        def never() -> bool:
            raise AssertionError("probed a backend that is off")

        env = {**OTHERS_OFF, "XDG_CONFIG_HOME": str(tmp_path / "xdg")}
        assert resolved_backend_set(
            repo_root=tmp_path, environ={**env, ENV: "0"}, is_scip_go_available=never) == ()
        assert resolved_backend_set(
            repo_root=tmp_path, environ=env, is_scip_go_available=lambda: True) == ("scip_go",)

    def test_the_default_probe_is_the_real_one_and_gets_the_repository(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import hypergumbo_core.scip_go_install as install

        asked: list[Path] = []
        env = {**OTHERS_OFF, ENV: "1"}
        monkeypatch.setattr(install, "is_scip_go_available", lambda repo_root: asked.append(repo_root) or True)
        assert resolved_backend_set(repo_root=tmp_path, environ=env) == ("scip_go",)
        assert asked == [tmp_path]
        monkeypatch.setattr(install, "is_scip_go_available", lambda repo_root: False)
        assert resolved_backend_set(repo_root=tmp_path, environ=env) == ()


class TestTheFlag:
    @pytest.fixture(autouse=True)
    def _scrub(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for name in (ENV, SCIP_PYTHON_ENV_VAR, SCIP_TYPESCRIPT_ENV_VAR, RUST_ANALYZER_ENV_VAR):
            monkeypatch.delenv(name, raising=False)

    def test_it_is_an_accepted_choice(self) -> None:
        assert "scip-go" in BACKEND_CHOICES
        assert build_parser().parse_args(["--backend", "scip-go", "cache-status"]).backend == "scip-go"

    @pytest.mark.parametrize("package, program", [(False, True), (True, False)])
    def test_a_missing_half_exits_two_saying_how_to_set_it_up(
        self, capsys: pytest.CaptureFixture[str], package: bool, program: bool,
    ) -> None:
        with patch("hypergumbo_core.scip_go_install.is_scip_go_integration_installed", return_value=package), \
             patch("hypergumbo_core.scip_go_install.is_scip_go_available", return_value=program):
            with pytest.raises(SystemExit) as exited:
                main(["--backend", "scip-go", "cache-status", "--quiet"])
        assert exited.value.code == 2
        assert ENV not in os.environ
        err = capsys.readouterr().err
        assert "--backend scip-go isn't set up yet" in err
        assert "hypergumbo install-backend scip-go" in err
        assert "reads Go with its built-in analyzer" in err

    def test_present_and_available_sets_the_transport_and_no_other(self) -> None:
        with patch("hypergumbo_core.scip_go_install.is_scip_go_integration_installed", return_value=True), \
             patch("hypergumbo_core.scip_go_install.is_scip_go_available", return_value=True), \
             patch("hypergumbo_core.cli.cmd_cache_status", return_value=0):
            assert main(["--backend", "scip-go", "cache-status", "--quiet"]) == 0
        assert os.environ.get(ENV) == "1"
        for other in (SCIP_PYTHON_ENV_VAR, SCIP_TYPESCRIPT_ENV_VAR, RUST_ANALYZER_ENV_VAR):
            assert other not in os.environ

    def test_tree_sitter_turns_it_off(self) -> None:
        with patch("hypergumbo_core.cli.cmd_cache_status", return_value=0):
            assert main(["--backend", "tree-sitter", "cache-status", "--quiet"]) == 0
        assert os.environ.get(ENV) == "0"
