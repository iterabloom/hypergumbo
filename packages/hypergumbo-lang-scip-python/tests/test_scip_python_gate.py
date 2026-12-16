# SPDX-License-Identifier: AGPL-3.0-or-later
"""The scip-python gate: the ADR-0045 chain, on by default, plus the binary probe."""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_lang_scip_python.gate import ENV_VAR_NAME, should_use_scip_python_backend


def test_env_var_name_is_the_shared_one() -> None:
    assert ENV_VAR_NAME == "HYPERGUMBO_SCIP_PYTHON"


def test_with_nothing_said_it_runs_when_installed() -> None:
    assert should_use_scip_python_backend(environ={}, is_available=lambda: True) is True
    assert should_use_scip_python_backend(environ={}, is_available=lambda: False) is False


def test_opted_in_and_installed_runs_it() -> None:
    assert should_use_scip_python_backend(environ={ENV_VAR_NAME: "1"}, is_available=lambda: True) is True


def test_opted_in_but_not_installed_falls_through_silently() -> None:
    assert should_use_scip_python_backend(environ={ENV_VAR_NAME: "1"}, is_available=lambda: False) is False


def test_the_flag_outranks_the_environment() -> None:
    assert should_use_scip_python_backend(backend_flag="tree-sitter", environ={ENV_VAR_NAME: "1"}, is_available=lambda: True) is False
    assert should_use_scip_python_backend(backend_flag="scip-python", environ={ENV_VAR_NAME: "0"}, is_available=lambda: True) is True


def test_the_users_config_is_the_durable_opt_out(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (tmp_path / "xdg" / "hypergumbo").mkdir(parents=True)
    (tmp_path / "xdg" / "hypergumbo" / "config.toml").write_text("[backends]\nscip_python = false\n")
    env = {"XDG_CONFIG_HOME": str(tmp_path / "xdg")}
    assert should_use_scip_python_backend(environ=env, repo_root=repo, is_available=lambda: True) is False
    elsewhere = {"XDG_CONFIG_HOME": str(tmp_path / "none")}
    assert should_use_scip_python_backend(environ=elsewhere, repo_root=repo, is_available=lambda: True) is True


def test_the_analysed_repositorys_config_cannot_decide_it(tmp_path: Path) -> None:
    """ADR-0045 ruling 3, on the live registration: scip-python's index run
    starts pip and python in the project, so the project's own file may not
    carry the key. Control: the user's file may."""
    from hypergumbo_core.user_config import ConfigError, load_layered_config, project_forbidden_settings

    assert "backends.scip_python" in project_forbidden_settings()
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".hypergumbo.toml").write_text("[backends]\nscip_python = false\n")
    env = {"XDG_CONFIG_HOME": str(tmp_path / "xdg")}
    with pytest.raises(ConfigError, match="cannot be set by the repository being analysed"):
        load_layered_config(repo_root=repo, environ=env)
    assert should_use_scip_python_backend(environ=env, repo_root=repo, is_available=lambda: True) is True


def test_the_default_probe_is_the_real_one(monkeypatch) -> None:
    import hypergumbo_core.scip_python_install as install

    monkeypatch.setattr(install, "is_scip_python_available", lambda **_: True)
    assert should_use_scip_python_backend(environ={ENV_VAR_NAME: "1"}) is True
