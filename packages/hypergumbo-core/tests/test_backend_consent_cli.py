# SPDX-License-Identifier: AGPL-3.0-or-later
"""The command line's side of the backends: the flag, the question, the defaults."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from hypergumbo_core import backend_consent, backend_selection, cli

from test_cli_module_surface import cli_source_trees

ENTRY_POINTS = {"_get_or_run_analysis", "run_survey", "generate_sketch"}


def test_every_command_that_analyses_asks_first() -> None:
    """Derived from the source, so a new command cannot analyse without asking."""
    analysing = set()
    for node in [n for tree in cli_source_trees() for n in tree.body]:
        if isinstance(node, ast.FunctionDef) and node.name.startswith("cmd_"):
            called = {n.func.id for n in ast.walk(node) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
            if called & ENTRY_POINTS:
                analysing.add(node.name)
    assert {"cmd_sketch", "cmd_run", "cmd_slice"} <= analysing, "the scan reaches the commands"
    assert {f.__name__ for f in cli._commands_that_analyse()} == analysing


@pytest.fixture()
def java_repo(tmp_path: Path, monkeypatch) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "pom.xml").write_text("<project/>")
    (repo / "A.java").write_text("class A {}\n")
    monkeypatch.setattr(backend_consent, "_installed", lambda backend, _root: backend == "scip_java")
    monkeypatch.setattr(backend_consent, "_at_a_terminal", lambda: False)
    return repo


def test_without_a_terminal_the_command_stops_before_any_analysis(java_repo: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "run_survey", lambda *a, **k: pytest.fail("analysed without an answer"))
    assert cli.main(["survey", str(java_repo)]) == 2
    err = capsys.readouterr().err
    assert err.startswith("hypergumbo: error: This repository has a Maven build")
    assert "--backend tree-sitter" in err


def test_the_flag_answers_and_so_does_a_map_already_made(java_repo: Path, tmp_path: Path, monkeypatch, capsys) -> None:
    out = tmp_path / "map.json"
    assert cli.main(["survey", str(java_repo), "--backend", "tree-sitter", "--out", str(out), "--no-sketch-fan-out"]) == 0
    monkeypatch.delenv("HYPERGUMBO_SCIP_JAVA", raising=False)
    assert cli.main(["symbols", str(java_repo), "--input", str(out)]) == 0
    assert cli.main(["symbols", str(java_repo)]) == 2, "without --input it could analyse, so it asks"
    capsys.readouterr()


def test_the_flag_may_name_more_than_one_backend() -> None:
    parser = cli.build_parser()
    argv = ["--backend", "rust-analyzer", "survey", ".", "--backend=scip-java", "--backend", "scip-java", "--", "--backend"]
    assert cli._strip_backend_flag(argv, parser) == (["survey", ".", "--", "--backend"], ["rust-analyzer", "scip-java"])
    assert cli._strip_backend_flag(["survey"], parser) == (["survey"], [])


def test_tree_sitter_means_no_other_backend(capsys) -> None:
    with pytest.raises(SystemExit) as stopped:
        cli._strip_backend_flag(["--backend", "tree-sitter", "--backend", "scip-java"], cli.build_parser())
    assert stopped.value.code == 2
    assert "tree-sitter means no other backend" in capsys.readouterr().err


def test_scip_python_is_on_when_installed_unless_turned_off(tmp_path: Path) -> None:
    def running(environ: dict) -> tuple:
        return backend_selection.resolved_backend_set(
            repo_root=tmp_path, environ=environ, is_available=lambda: True, is_scip_python_available=lambda: True,
            is_scip_typescript_available=lambda: False, is_scip_go_available=lambda: False,
            is_scip_java_available=lambda: True)

    env = {"XDG_STATE_HOME": str(tmp_path / "s"), "XDG_CONFIG_HOME": str(tmp_path / "c")}
    assert running(env) == ("scip_python",), "rust-analyzer and scip-java wait for an answer"
    assert running({**env, "HYPERGUMBO_SCIP_PYTHON": "0"}) == ()
