# SPDX-License-Identifier: AGPL-3.0-or-later
"""The scip-typescript gate: the ADR-0045 chain, a default of on, and the binary probe."""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_scip_typescript.gate import ENV_VAR_NAME, should_use_scip_typescript_backend


def test_env_var_name_is_the_shared_one() -> None:
    assert ENV_VAR_NAME == "HYPERGUMBO_SCIP_TYPESCRIPT"


def test_silent_tiers_run_it_when_installed() -> None:
    """The built-in default is on: installed and nothing said, it runs."""
    assert should_use_scip_typescript_backend(environ={}, is_available=lambda: True) is True
    assert should_use_scip_typescript_backend(environ={}, is_available=lambda: False) is False


def test_the_environment_turns_it_off_without_a_probe() -> None:
    def never() -> bool:
        raise AssertionError("probed a backend turned off")

    assert should_use_scip_typescript_backend(environ={ENV_VAR_NAME: "0"}, is_available=never) is False


def test_opted_in_and_installed_runs_it() -> None:
    assert should_use_scip_typescript_backend(environ={ENV_VAR_NAME: "1"}, is_available=lambda: True) is True


def test_opted_in_but_not_installed_falls_through_silently() -> None:
    assert should_use_scip_typescript_backend(environ={ENV_VAR_NAME: "1"}, is_available=lambda: False) is False


def test_the_flag_outranks_the_environment() -> None:
    assert should_use_scip_typescript_backend(backend_flag="tree-sitter", environ={ENV_VAR_NAME: "1"}, is_available=lambda: True) is False
    assert should_use_scip_typescript_backend(backend_flag="scip-typescript", environ={ENV_VAR_NAME: "0"}, is_available=lambda: True) is True


def test_a_project_config_is_the_durable_opt_out(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".hypergumbo.toml").write_text("[backends]\nscip_typescript = false\n")
    env = {"XDG_CONFIG_HOME": str(tmp_path / "xdg")}
    assert should_use_scip_typescript_backend(environ=env, repo_root=repo, is_available=lambda: True) is False
    assert should_use_scip_typescript_backend(environ=env, repo_root=tmp_path, is_available=lambda: True) is True


def test_the_default_probe_is_the_real_one(monkeypatch) -> None:
    import hypergumbo_core.scip_typescript_install as install

    monkeypatch.setattr(install, "is_scip_typescript_available", lambda **_: True)
    assert should_use_scip_typescript_backend(environ={ENV_VAR_NAME: "1"}) is True
