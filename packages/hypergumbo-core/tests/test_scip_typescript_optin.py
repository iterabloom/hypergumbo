# SPDX-License-Identifier: AGPL-3.0-or-later
"""The scip-typescript backend's selection, install steps, CLI arm and launch wrapper.

The backend is the third opt-in arm and the second whose indexer executes
nothing of the analysed repository, so everything here is what the
scip-python backend has: flag > environment > ``[backends] scip_typescript``
in the config tiers; and then, unlike the others, a built-in default of ON; ``--backend scip-typescript`` gated on the wrapper
package and the binary with the install steps printed at exit 2;
``--backend tree-sitter`` an explicit OFF; and one declared launch wrapper in
the ``analyser_backend`` zone.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional
from unittest.mock import patch

import pytest

from hypergumbo_core.backend_selection import (
    RUST_ANALYZER_ENV_VAR,
    SCIP_GO_ENV_VAR,
    SCIP_PYTHON_ENV_VAR,
    SCIP_TYPESCRIPT_ENV_VAR,
    resolve_scip_python_optin,
    SCIP_TYPESCRIPT_DEFAULT,
    resolve_scip_typescript_optin,
    resolved_backend_set,
    scip_typescript_enabled,
)
from hypergumbo_core.cli import BACKEND_CHOICES, build_parser, main
from hypergumbo_core.install_steps import (
    SCIP_TYPESCRIPT_REFERENCE,
    scip_python_install_steps,
    scip_typescript_install_steps,
)

ENV = SCIP_TYPESCRIPT_ENV_VAR
HOME = Path("/home/u")
LOCAL_BIN_ON_PATH = {"PATH": "/usr/bin:/home/u/.local/bin"}


def _which(*present: str):
    def which(name: str) -> Optional[str]:
        return f"/usr/bin/{name}" if name in present else None
    return which


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def a_registered_typescript_arm():
    """The config tier accepts ``backends.<name>`` only for a registered arm
    that declares it executes nothing."""
    from hypergumbo_core.analyze import registry as reg
    from hypergumbo_core.analyze.base import AnalysisResult
    from hypergumbo_core.analyze.registry import (
        SPAN_ROLE_TOKEN, MergeAnchor, as_emitted, register_analyzer,
    )

    saved, saved_flag = dict(reg._ANALYZER_REGISTRY), reg._discovered
    reg._ANALYZER_REGISTRY.clear()
    reg._discovered = True
    register_analyzer("scip_typescript", languages=["typescript", "javascript"], backend="scip",
                      priority=45,
                      merge=MergeAnchor(name_key=as_emitted, span_role=SPAN_ROLE_TOKEN))(
        lambda root: AnalysisResult(symbols=[], edges=[], run=None))
    yield
    reg._ANALYZER_REGISTRY.clear()
    reg._ANALYZER_REGISTRY.update(saved)
    reg._discovered = saved_flag


class TestTheOptin:
    def test_the_flag_outranks_the_environment_both_ways(self) -> None:
        assert resolve_scip_typescript_optin(flag_choice="scip-typescript", environ={ENV: "0"}) is True
        assert resolve_scip_typescript_optin(flag_choice="tree-sitter", environ={ENV: "1"}) is False
        assert resolve_scip_typescript_optin(flag_choice=None, environ={ENV: "yes"}) is True
        assert resolve_scip_typescript_optin(flag_choice=None, environ={ENV: "garbage"}) is False

    def test_another_backends_flag_says_nothing_about_this_one(self) -> None:
        assert resolve_scip_typescript_optin(flag_choice="scip-python", environ={}) is None
        assert resolve_scip_typescript_optin(flag_choice="rust-analyzer", environ={}) is None
        assert resolve_scip_python_optin(flag_choice="scip-typescript", environ={}) is None

    def test_the_config_tiers_are_consulted_below_the_environment(
        self, tmp_path: Path, a_registered_typescript_arm: None,
    ) -> None:
        repo = tmp_path / "repo"
        _write(repo / ".hypergumbo.toml", "[backends]\nscip_typescript = true\n")
        env = {"XDG_CONFIG_HOME": str(tmp_path / "xdg")}
        assert resolve_scip_typescript_optin(environ=env, repo_root=repo) is True
        assert resolve_scip_typescript_optin(environ={**env, ENV: "0"}, repo_root=repo) is False
        assert resolve_scip_typescript_optin(environ=env) is None  # no repo, no config tier

    def test_the_project_tier_outranks_the_user_tier(
        self, tmp_path: Path, a_registered_typescript_arm: None,
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        _write(tmp_path / "xdg" / "hypergumbo" / "config.toml", "[backends]\nscip_typescript = true\n")
        env = {"XDG_CONFIG_HOME": str(tmp_path / "xdg")}
        assert resolve_scip_typescript_optin(environ=env, repo_root=repo) is True
        _write(repo / ".hypergumbo.toml", "[backends]\nscip_typescript = false\n")
        assert resolve_scip_typescript_optin(environ=env, repo_root=repo) is False

    def test_the_python_key_does_not_turn_this_backend_on(
        self, tmp_path: Path, a_registered_typescript_arm: None,
    ) -> None:
        """One helper resolves both preference backends: each reads its own key."""
        repo = tmp_path / "repo"
        _write(repo / ".hypergumbo.toml", "[backends]\nscip_typescript = true\n")
        env = {"XDG_CONFIG_HOME": str(tmp_path / "xdg")}
        assert resolve_scip_python_optin(environ=env, repo_root=repo) is None
        assert resolve_scip_python_optin(environ={**env, ENV: "1"}, repo_root=repo) is None


class TestOnByDefault:
    """No tier has an opinion: on. Every tier can still say off."""

    def test_the_default_is_on_and_every_tier_can_turn_it_off(
        self, tmp_path: Path, a_registered_typescript_arm: None,
    ) -> None:
        env = {"XDG_CONFIG_HOME": str(tmp_path / "xdg")}
        repo = tmp_path / "repo"
        repo.mkdir()
        assert SCIP_TYPESCRIPT_DEFAULT is True
        assert scip_typescript_enabled(environ=env, repo_root=repo) is True
        assert scip_typescript_enabled(environ={**env, ENV: "0"}, repo_root=repo) is False
        assert scip_typescript_enabled(flag_choice="tree-sitter", environ=env, repo_root=repo) is False
        _write(repo / ".hypergumbo.toml", "[backends]\nscip_typescript = false\n")
        assert scip_typescript_enabled(environ=env, repo_root=repo) is False
        _write(tmp_path / "xdg" / "hypergumbo" / "config.toml",
               "[backends]\nscip_typescript = false\n")
        (repo / ".hypergumbo.toml").unlink()
        assert scip_typescript_enabled(environ=env, repo_root=repo) is False
        assert scip_typescript_enabled(environ={**env, ENV: "1"}, repo_root=repo) is True

    def test_the_chain_itself_still_says_nothing_when_nothing_is_said(self) -> None:
        """The CLI's flag transport reads the chain, not the default:
        ``--backend rust-analyzer`` must not require this backend's binary."""
        assert resolve_scip_typescript_optin(flag_choice="rust-analyzer", environ={}) is None


class TestTheResolvedBackendSet:
    def test_it_names_the_arm_when_it_will_run(self, tmp_path: Path) -> None:
        env = {RUST_ANALYZER_ENV_VAR: "1", SCIP_PYTHON_ENV_VAR: "1", ENV: "1", SCIP_GO_ENV_VAR: "0"}
        probes = {"is_available": lambda: True, "is_scip_python_available": lambda: True}
        assert resolved_backend_set(
            repo_root=tmp_path, environ=env, is_scip_typescript_available=lambda: True, **probes,
        ) == ("rust_analyzer", "scip_python", "scip_typescript")
        assert resolved_backend_set(
            repo_root=tmp_path, environ=env, is_scip_typescript_available=lambda: False, **probes,
        ) == ("rust_analyzer", "scip_python")

    def test_an_arm_that_is_off_is_not_probed(self, tmp_path: Path) -> None:
        def never() -> bool:
            raise AssertionError("probed a backend nobody enabled")

        assert resolved_backend_set(
            repo_root=tmp_path, environ={ENV: "0", SCIP_PYTHON_ENV_VAR: "0", SCIP_GO_ENV_VAR: "0"}, is_available=never,
            is_scip_python_available=never, is_scip_typescript_available=never,
        ) == ()

    def test_with_nothing_said_this_arm_is_on_when_installed(
        self, tmp_path: Path, a_registered_typescript_arm: None,
    ) -> None:
        """The built-in default: on. rust-analyzer waits for an answer and is not probed."""
        def never() -> bool:
            raise AssertionError("probed a backend nobody enabled")

        env = {"XDG_CONFIG_HOME": str(tmp_path / "xdg"), SCIP_PYTHON_ENV_VAR: "0", SCIP_GO_ENV_VAR: "0"}
        repo = tmp_path / "repo"
        repo.mkdir()
        assert resolved_backend_set(
            repo_root=repo, environ=env, is_available=never,
            is_scip_python_available=never, is_scip_typescript_available=lambda: True,
        ) == ("scip_typescript",)
        assert resolved_backend_set(
            repo_root=repo, environ=env, is_available=never,
            is_scip_python_available=never, is_scip_typescript_available=lambda: False,
        ) == ()

    def test_the_default_probe_is_the_real_one(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import hypergumbo_core.scip_typescript_install as install

        monkeypatch.setattr(install, "is_scip_typescript_available", lambda **_: True)
        assert resolved_backend_set(
            repo_root=tmp_path, environ={ENV: "1", SCIP_PYTHON_ENV_VAR: "0", SCIP_GO_ENV_VAR: "0"}) == ("scip_typescript",)
        monkeypatch.setattr(install, "is_scip_typescript_available", lambda **_: False)
        assert resolved_backend_set(
            repo_root=tmp_path, environ={ENV: "1", SCIP_PYTHON_ENV_VAR: "0", SCIP_GO_ENV_VAR: "0"}) == ()


class TestTheInstallSteps:
    def test_with_npm_present_the_steps_are_the_install_and_the_check(self) -> None:
        text = scip_typescript_install_steps(
            which=_which("npm"), environ=LOCAL_BIN_ON_PATH, home=HOME, platform="linux")
        commands = [line.strip() for line in text.splitlines() if line.startswith("  ")]
        assert commands == [
            "# scip-typescript, into ~/.local/bin (no root needed):",
            'npm install -g --prefix "$HOME/.local" @sourcegraph/scip-typescript@0.4.0',
            "# check: this prints 0.4.0",
            "scip-typescript --version",
        ]
        assert text.startswith("scip-typescript 0.4.0 is not installed, or not on PATH.")
        assert f"Reference: {SCIP_TYPESCRIPT_REFERENCE}" in text

    def test_without_npm_node_comes_first(self) -> None:
        text = scip_typescript_install_steps(
            which=_which(), environ=LOCAL_BIN_ON_PATH, home=HOME, platform="linux")
        assert text.index("nvm install --lts") < text.index("@sourcegraph/scip-typescript@0.4.0")

    def test_a_broken_binary_names_the_node_it_needs(self) -> None:
        text = scip_typescript_install_steps(
            which=_which("npm", "scip-typescript"), environ=LOCAL_BIN_ON_PATH, home=HOME,
            platform="linux")
        assert text.startswith(
            "/usr/bin/scip-typescript was found, but `scip-typescript --version` failed. "
            "It runs on Node.js 18 or newer")

    def test_each_indexer_names_its_own_package_and_node(self) -> None:
        python = scip_python_install_steps(
            which=_which("npm", "scip-python"), environ=LOCAL_BIN_ON_PATH, home=HOME,
            platform="linux")
        assert "Node.js 16 or newer" in python and "scip-typescript" not in python
        assert "@sourcegraph/scip-python@0.6.6" in python

    def test_the_defaults_read_this_machine(self) -> None:
        assert "scip-typescript --version" in scip_typescript_install_steps()


class TestTheFlag:
    @pytest.fixture(autouse=True)
    def _scrub(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for name in (ENV, SCIP_PYTHON_ENV_VAR, RUST_ANALYZER_ENV_VAR):
            monkeypatch.delenv(name, raising=False)

    def test_it_is_an_accepted_choice(self) -> None:
        assert "scip-typescript" in BACKEND_CHOICES
        parsed = build_parser().parse_args(["--backend", "scip-typescript", "cache-status"])
        assert parsed.backend == "scip-typescript"

    def test_a_missing_package_exits_two_saying_how_to_set_it_up(
        self, capsys: pytest.CaptureFixture[str],
    ) -> None:
        with patch("hypergumbo_core.scip_typescript_install.is_scip_typescript_integration_installed",
                   return_value=False):
            with pytest.raises(SystemExit) as exc_info:
                main(["--backend", "scip-typescript", "cache-status", "--quiet"])
        assert exc_info.value.code == 2
        assert ENV not in os.environ
        err = capsys.readouterr().err
        assert "--backend scip-typescript isn't set up yet" in err
        assert "hypergumbo install-backend scip-typescript" in err

    def test_a_missing_binary_exits_two_the_same_way(
        self, capsys: pytest.CaptureFixture[str],
    ) -> None:
        with patch("hypergumbo_core.scip_typescript_install.is_scip_typescript_integration_installed",
                   return_value=True), \
             patch("hypergumbo_core.scip_typescript_install.is_scip_typescript_available",
                   return_value=False):
            with pytest.raises(SystemExit) as exc_info:
                main(["--backend", "scip-typescript", "cache-status", "--quiet"])
        assert exc_info.value.code == 2
        assert ENV not in os.environ
        err = capsys.readouterr().err
        assert "--backend scip-typescript isn't set up yet" in err
        assert "hypergumbo install-backend scip-typescript" in err

    def test_present_and_available_sets_the_transport_and_no_other(self) -> None:
        with patch("hypergumbo_core.scip_typescript_install.is_scip_typescript_integration_installed",
                   return_value=True), \
             patch("hypergumbo_core.scip_typescript_install.is_scip_typescript_available",
                   return_value=True), \
             patch("hypergumbo_core.cli.cmd_cache_status", return_value=0):
            assert main(["--backend", "scip-typescript", "cache-status", "--quiet"]) == 0
        assert os.environ.get(ENV) == "1"
        assert SCIP_PYTHON_ENV_VAR not in os.environ and RUST_ANALYZER_ENV_VAR not in os.environ

    def test_tree_sitter_turns_it_off(self) -> None:
        with patch("hypergumbo_core.cli.cmd_cache_status", return_value=0):
            assert main(["--backend", "tree-sitter", "cache-status", "--quiet"]) == 0
        assert os.environ.get(ENV) == "0"

    def test_the_python_flag_leaves_it_alone_and_keeps_its_own_message(
        self, capsys: pytest.CaptureFixture[str],
    ) -> None:
        with patch("hypergumbo_core.scip_python_install.is_scip_python_integration_installed",
                   return_value=False):
            with pytest.raises(SystemExit):
                main(["--backend", "scip-python", "cache-status", "--quiet"])
        err = capsys.readouterr().err
        assert "hypergumbo install-backend scip-python" in err
        assert ENV not in os.environ
