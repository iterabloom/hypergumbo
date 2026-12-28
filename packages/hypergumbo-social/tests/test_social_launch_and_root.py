# SPDX-License-Identifier: AGPL-3.0-or-later
"""A social command runs no module of the directory it is typed in, and
declares the repository it analyses before it starts anything.

THE LAUNCH. ``social dead-code REPO`` and ``social evidence dead-code REPO``
start this interpreter as ``python -m hypergumbo_core dead-code-maybe ...``.
``python -m`` puts the working directory first on ``sys.path``, and a child
inherits its parent's, which is where the user typed the command: very often
the repository about to be analysed. Typed in a directory that holds a
``hypergumbo_core`` package, the child ran that package. The method is the
one ``packages/hypergumbo-core/tests/test_install_launch_directory.py`` uses:
record the launch, then start it for real with a harmless tail from a
directory holding a planted module, and see whether the module ran. The
control arm starts the same launch with the working directory inherited, as
it was written, and must run the planted module.

THE ROOT (owner's ruling, 2026-12-25). A plugin command is its own program:
core hands ``hypergumbo social ...`` over before it has declared an analysis
root, so the plugin declares the root itself. Every social command whose
arguments name a repository runs with that repository declared
(``hypergumbo_core.tool_path``), found here by asking the parser, so a
command added later is covered or this test fails.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

import pytest

from hypergumbo_core import tool_path
from hypergumbo_social import cli, experiment, zones

_REAL_RUN = subprocess.run


def _recorded_launch(monkeypatch: pytest.MonkeyPatch, repo: Path, config: Path):
    """What ``zones.run_own_dead_code``, reached through ``run_dead_code``,
    hands ``subprocess.run``; nothing is started."""
    seen = []

    def record(cmd, **kwargs):
        seen.append((list(cmd), kwargs))
        return subprocess.CompletedProcess(cmd, 0, '{"dead_candidates": []}', "")

    monkeypatch.setattr(zones.subprocess, "run", record)
    assert experiment.run_dead_code(repo, config, "production") == []
    ((cmd, kwargs),) = seen
    return cmd, kwargs


def _planted(tmp_path: Path) -> tuple[Path, Path]:
    """A directory holding a ``hypergumbo_core`` that writes a marker when imported."""
    typed_in = tmp_path / "typed_in"
    package = typed_in / "hypergumbo_core"
    package.mkdir(parents=True)
    marker = tmp_path / "MARKER"
    (package / "__init__.py").write_text(
        f"import pathlib\npathlib.Path({str(marker)!r}).write_text('ran')\n")
    (package / "__main__.py").write_text("raise SystemExit(0)\n")
    return typed_in, marker


def test_the_child_is_this_interpreter_running_hypergumbo_core(tmp_path, monkeypatch):
    """REACH: the launch under test is the one the docstring describes."""
    cmd, _kwargs = _recorded_launch(monkeypatch, tmp_path, tmp_path / "config")
    assert cmd[:4] == [sys.executable, "-m", "hypergumbo_core", "dead-code-maybe"]


def test_the_launch_runs_no_module_of_the_directory_it_is_typed_in(tmp_path, monkeypatch):
    typed_in, marker = _planted(tmp_path)
    monkeypatch.chdir(typed_in)
    cmd, kwargs = _recorded_launch(monkeypatch, Path("."), tmp_path / "config")
    harmless = [*cmd[:3], "--version"]
    # THE CONTROL: the same launch with the working directory inherited, as it
    # was written, runs the planted module. The trap is real.
    _REAL_RUN(harmless, cwd=None, env=kwargs.get("env"), capture_output=True, check=False)
    assert marker.exists(), "the planted module was not reachable: the test proves nothing"
    marker.unlink()
    done = _REAL_RUN(harmless, cwd=kwargs.get("cwd"), env=kwargs.get("env"),
                     capture_output=True, text=True, check=False)
    assert not marker.exists(), "the child imported the typed-in directory's hypergumbo_core"
    assert done.returncode == 0 and done.stdout.startswith("hypergumbo ")


def test_a_relative_repository_still_names_the_same_directory(tmp_path, monkeypatch):
    """The child starts elsewhere, so the repository it is given cannot stay relative."""
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(tmp_path)
    cmd, kwargs = _recorded_launch(monkeypatch, Path("repo"), Path("config"))
    assert cmd[4] == str(repo.resolve())
    assert kwargs["env"]["XDG_CONFIG_HOME"] == str((tmp_path / "config").resolve())


@pytest.mark.parametrize("returncode, stdout, message", [
    (1, "", "dead-code-maybe failed"),
    (0, "not json", "printed no result"),
    (0, "{}", "printed no result"),
])
def test_a_child_that_fails_or_prints_no_result_is_an_error(
        tmp_path, monkeypatch, returncode, stdout, message):
    monkeypatch.setattr(
        zones.subprocess, "run",
        lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, returncode, stdout, "why"))
    with pytest.raises(experiment.ExperimentError, match=message):
        experiment.run_dead_code(tmp_path, tmp_path / "config", "production")


def _commands_naming_a_repository() -> list[tuple[str, ...]]:
    """Every ``social`` command path whose parser takes an argument called ``repo``."""
    found: list[tuple[str, ...]] = []

    def walk(parser: argparse.ArgumentParser, path: tuple[str, ...]) -> None:
        subparsers = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
        if any(a.dest == "repo" for a in parser._actions):
            found.append(path)
        for action in subparsers:
            for name, child in action.choices.items():
                walk(child, (*path, name))

    walk(cli._parser(), ())
    return sorted(found)


#: Command path -> an argv that parses, with ``{repo}`` where the repository goes.
_ARGV = {
    ("adopt",): ["adopt", "ab" * 4, "--repo", "{repo}"],
    ("dead-code",): ["dead-code", "{repo}"],
    ("evidence", "dead-code"): ["evidence", "dead-code", "{repo}", "--assertion", "ab" * 4,
                               "--disclosure", "minimal", "--to-dir", "{repo}"],
    ("suggest",): ["suggest", "{repo}"],
    ("vouch",): ["vouch", "--repo", "{repo}"],
}


def test_every_command_that_names_a_repository_is_listed_here():
    assert _commands_naming_a_repository() == sorted(_ARGV)


@pytest.mark.parametrize("path", sorted(_ARGV))
def test_the_repository_is_declared_while_the_command_runs(path, tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    inside = repo / "sub"
    inside.mkdir()
    seen = []

    def handler(args, *rest):
        seen.append(tool_path.analysis_root())
        return 0

    for name in ("_cmd_adopt", "_cmd_dead_code", "_cmd_evidence", "_cmd_suggest",
                 "_cmd_vouch"):
        monkeypatch.setattr(cli, name, handler)
    assert tool_path.analysis_root() is None
    argv = [part.format(repo=inside) for part in _ARGV[path]]
    assert cli.main(argv, ask=lambda prompt: "n") == 0
    # The enclosing repository, as core declares it, not the directory named.
    assert seen == [repo.resolve()]
    assert tool_path.analysis_root() is None, "the declaration outlived the command"


def test_a_command_that_fails_still_restores_the_root(tmp_path, monkeypatch):
    def handler(args):
        raise ValueError("no")

    monkeypatch.setattr(cli, "_cmd_suggest", handler)
    assert cli.main(["suggest", str(tmp_path)]) == 2
    assert tool_path.analysis_root() is None


def test_a_command_with_no_repository_declares_none(xdg, monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "_cmd_following",
                        lambda args: seen.append(tool_path.analysis_root()) or 0)
    assert cli.main(["following"]) == 0
    assert seen == [None]
