# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-scip-java/src/hypergumbo_lang_scip_java/gate.py
"""The scip-java opt-in gate: flag > environment > trust grant, plus the launcher probe."""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.backend_trust import record_decision
from hypergumbo_lang_scip_java.gate import ENV_VAR_NAME, should_use_scip_java_backend


def test_env_var_name_is_the_shared_one() -> None:
    assert ENV_VAR_NAME == "HYPERGUMBO_SCIP_JAVA"


def test_silent_tiers_do_not_run_it() -> None:
    assert should_use_scip_java_backend(environ={}, is_available=lambda: True) is False


def test_opted_in_and_installed_runs_it() -> None:
    assert should_use_scip_java_backend(environ={ENV_VAR_NAME: "1"}, is_available=lambda: True) is True


def test_opted_in_but_not_installed_falls_through_silently() -> None:
    assert should_use_scip_java_backend(environ={ENV_VAR_NAME: "1"}, is_available=lambda: False) is False


def test_the_flag_outranks_the_environment() -> None:
    assert should_use_scip_java_backend(
        backend_flag="tree-sitter", environ={ENV_VAR_NAME: "1"}, is_available=lambda: True) is False
    assert should_use_scip_java_backend(
        backend_flag="scip-java", environ={ENV_VAR_NAME: "0"}, is_available=lambda: True) is True


def test_a_project_config_does_not_turn_it_on(tmp_path: Path) -> None:
    """The control for the next test: the analysed repository's own config
    file is not an opt-in for a backend that runs its build."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".hypergumbo.toml").write_text("[backends]\nscip_java = true\n")
    env = {"XDG_CONFIG_HOME": str(tmp_path / "xdg"), "XDG_STATE_HOME": str(tmp_path / "state")}
    assert should_use_scip_java_backend(environ=env, repo_root=repo, is_available=lambda: True) is False


def test_a_trust_grant_is_the_durable_opt_in(tmp_path: Path) -> None:
    import hypergumbo_lang_scip_java.analyzer  # registers scip_java

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "pom.xml").write_text("<project/>\n")
    env = {"XDG_STATE_HOME": str(tmp_path / "state")}
    record_decision(repo, "scip_java", True, environ=env)
    assert should_use_scip_java_backend(environ=env, repo_root=repo, is_available=lambda: True) is True
    (repo / "pom.xml").write_text("<project><build/></project>\n")
    assert should_use_scip_java_backend(environ=env, repo_root=repo, is_available=lambda: True) is False


def test_the_default_probe_is_the_real_one(monkeypatch: pytest.MonkeyPatch) -> None:
    import hypergumbo_core.scip_java_install as install

    monkeypatch.setattr(install, "is_scip_java_available", lambda **_: True)
    assert should_use_scip_java_backend(environ={ENV_VAR_NAME: "1"}) is True
    monkeypatch.setattr(install, "is_scip_java_available", lambda **_: False)
    assert should_use_scip_java_backend(environ={ENV_VAR_NAME: "1"}) is False
